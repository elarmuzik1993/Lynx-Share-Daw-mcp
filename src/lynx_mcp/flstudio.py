"""Exports to FL Studio that keep their notes: what an .flp really holds, and a version of the song FL can edit.

FL Studio has none of LYNX's own instruments and few of its effects, so LYNX exports those as audio: such a channel loses
its notes, and a track with such an effect is muted while a recording of it plays. Both are found by reading the .flp back,
not by a list of instruments here, so the answer is LYNX's own.
"""
from __future__ import annotations

import struct
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import music
from .client import LynxError
from .render import convert, feeding

PARALLEL = 3  # LYNX processes at once

# Events of the .flp format. Below 64 the value is one byte, below 128 two, below 192 four; above, a length and data.
CHANNEL, PATTERN, SAMPLE, NOTES, INSERT = 64, 65, 196, 224, 236
NOTE_BYTES = 24
INSERT_ON = 8


def read_flp(path: Path) -> dict:
    """notes: {pattern index: {channel index: count}}, samples: the files it plays, muted: the indexes of muted mixer tracks."""
    data = Path(path).read_bytes()
    try:
        if data[:4] != b"FLhd":
            raise ValueError
        at = 8 + struct.unpack_from("<I", data, 4)[0]
        if data[at:at + 4] != b"FLdt":
            raise ValueError
        end = at + 8 + struct.unpack_from("<I", data, at + 4)[0]
        at += 8
        if end > len(data):
            raise ValueError
        notes: dict[int, Counter] = defaultdict(Counter)
        samples, muted, pattern, insert = [], set(), 0, 0
        while at < end:
            event = data[at]
            at += 1
            if event < 192:
                size = 1 if event < 64 else 2 if event < 128 else 4
            else:
                size = shift = 0
                while True:
                    byte = data[at]
                    at += 1
                    size |= (byte & 127) << shift
                    shift += 7
                    if byte < 128:
                        break
            value = data[at:at + size]
            at += size
            if at > end:
                raise ValueError
            if event == PATTERN:
                pattern = int.from_bytes(value, "little") - 1
            elif event == NOTES:
                if size % NOTE_BYTES:
                    raise ValueError
                notes[pattern].update(struct.unpack_from("<H", value, i + 6)[0] for i in range(0, size, NOTE_BYTES))
            elif event == SAMPLE:
                samples.append(value.decode("utf-16-le").rstrip("\0"))
            elif event == INSERT:
                if not value[4] & INSERT_ON:
                    muted.add(insert)
                insert += 1
    except (ValueError, IndexError, struct.error):
        raise LynxError(f"{path} is not an FL Studio project this server can read") from None
    return {"notes": {p: dict(c) for p, c in notes.items()}, "samples": samples, "muted": muted}


def _counts(document: dict) -> dict[int, Counter]:
    return {i: Counter(n[2] for n in p.get("notes", [])) for i, p in enumerate(document["patterns"])}


def compare(document: dict, flp: dict) -> dict:
    """What the .flp lacks: channels without all their notes, tracks that only play as audio, and files that are gone."""
    lost: dict[int, dict] = {}
    for p, wanted in _counts(document).items():
        for c, count in wanted.items():
            missing = count - flp["notes"].get(p, {}).get(c, 0)
            if missing > 0 and c < len(document["channels"]):
                row = lost.setdefault(c, {"channel": document["channels"][c]["name"], "index": c, "notes_missing": 0, "patterns": []})
                row["notes_missing"] += missing
                row["patterns"].append(document["patterns"][p]["name"])
    mixer = document["mixer"]
    solo = any(t.get("solo") for t in mixer)
    silent = {i for i, t in enumerate(mixer) if t.get("muted") or (solo and i and not t.get("solo"))}
    frozen = []
    for i in sorted(flp["muted"] - silent):
        if i < len(mixer):
            through = feeding(mixer, i)
            frozen.append({"track": mixer[i]["name"], "index": i, "effects": [effect_name(e) for e in mixer[i].get("effects", []) if e.get("on", True)],
                           "channels": [c["name"] for c in document["channels"] if c.get("mixer", 0) in through]})
    # FL writes its own library as %FLStudioFactoryData%, which only FL can resolve.
    gone = sorted({s for s in flp["samples"] if s and not s.startswith("%") and not Path(s).is_file()})
    return {"notes_lost": list(lost.values()), "tracks_as_audio": frozen, "files_missing": gone}


def effect_name(effect: dict) -> str:
    return str(effect.get("title") or effect.get("name") or effect.get("kind") or "effect")


def foresee(document: dict) -> dict:
    """compare() for an export that has not been made. Without a song to render, LYNX answers in a second or two."""
    with tempfile.TemporaryDirectory(prefix="lynx-mcp-") as folder:
        target = Path(folder) / "check.flp"
        convert({**document, "playlist": []}, target)
        return compare(document, read_flp(target))


# --- a version FL can edit --------------------------------------------------------------------------------------------

def _bypassed(document: dict, off: dict[int, set[int]]) -> dict:
    """The document with these effect slots switched off, by mixer track. They keep their place, so automation still fits."""
    mixer = list(document["mixer"])
    for track, slots in off.items():
        effects = [{**e, "on": False} if i in slots else e for i, e in enumerate(mixer[track].get("effects", []))]
        mixer[track] = {**mixer[track], "effects": effects}
    return {**document, "mixer": mixer}


def _lynx_only(document: dict, tracks: list[int]) -> dict[int, set[int]]:
    """The effect slots that make LYNX record these tracks, found by leaving one effect on at a time."""
    on = {t: [i for i, e in enumerate(document["mixer"][t].get("effects", [])) if e.get("on", True)] for t in tracks}

    def attempt(turn: int) -> set[tuple[int, int]]:
        tried = {t: slots[turn] for t, slots in on.items() if turn < len(slots)}
        alone = _bypassed(document, {t: set(on[t]) - {tried.get(t)} for t in tracks})
        audio_only = {row["index"] for row in foresee(alone)["tracks_as_audio"]}
        return {(t, slot) for t, slot in tried.items() if t in audio_only}
    found: dict[int, set[int]] = {t: set() for t in tracks}
    with ThreadPoolExecutor(PARALLEL) as pool:
        for pairs in pool.map(attempt, range(max((len(s) for s in on.values()), default=0))):
            for track, slot in pairs:
                found[track].add(slot)
    # Effects that only stop the export together.
    still = {row["index"] for row in foresee(_bypassed(document, found))["tracks_as_audio"]} & set(tracks)
    return {**found, **{t: set(on[t]) for t in still}}


def _only_returns(document: dict, off: dict[int, set[int]]) -> list[int]:
    """Effect returns left with no effect: they would only double the dry sound, so they are better muted."""
    mixer, result = document["mixer"], []
    played = {c.get("mixer", 0) for c in document["channels"]}
    for track, slots in off.items():
        feeders = [t for i, t in enumerate(mixer) if i and any(s[0] == track for s in t.get("sends", []))]
        left = [e for i, e in enumerate(mixer[track].get("effects", [])) if e.get("on", True) and i not in slots]
        if track not in played and feeders and not left and all(t.get("toMaster", True) for t in feeders):
            result.append(track)
    return result


def _unused(document: dict) -> list[int]:
    """Channels without notes that LYNX would turn into a long silent recording, found by giving each one a note."""
    used = {n[2] for p in document["patterns"] for n in p.get("notes", [])}
    idle = [i for i, c in enumerate(document["channels"]) if i not in used and c["instrument"] != "audioClip"]
    if not idle or not document["patterns"]:
        return []
    first, *rest = document["patterns"]
    asked = {**first, "notes": [*first.get("notes", []), *([0, music.PPQ, i, 60, 0.8] for i in idle)]}
    lost = {row["index"] for row in foresee({**document, "patterns": [asked, *rest]})["notes_lost"]}
    return [i for i in idle if i in lost]


def _placeholder(channel: dict) -> dict:
    """An empty sampler with the channel's name, level and mixer track, for the user to put an instrument on in FL."""
    return {**{k: v for k, v in channel.items() if k not in ("synthSettings", "modelParams", "sample", "samplerSettings")}, "instrument": "sampler"}


def make_editable(document: dict, found: dict) -> tuple[dict, dict]:
    """The song with empty channels for the instruments, and without the effects, that LYNX would turn into audio.

    Returns it with what was changed. Every note stays where it was.
    """
    tracks = [row["index"] for row in found["tracks_as_audio"]]
    off = _lynx_only(document, tracks) if tracks else {}
    result = _bypassed(document, off)
    returns = _only_returns(document, off)
    for track in returns:
        result["mixer"][track] = {**result["mixer"][track], "muted": True}
    empty = sorted([row["index"] for row in found["notes_lost"]] + _unused(document))
    result["channels"] = [_placeholder(c) if i in empty else c for i, c in enumerate(document["channels"])]
    notes = sum(_counts(document).values(), Counter())
    channels, mixer = document["channels"], document["mixer"]
    return result, {
        "placeholders": [{"channel": channels[c]["name"], "was": channels[c]["instrument"], "notes": notes[c],
                          "mixer_track": mixer[channels[c].get("mixer", 0)]["name"]} for c in empty],
        "effects_left_out": [{"track": mixer[t]["name"], "effects": [effect_name(mixer[t]["effects"][i]) for i in sorted(slots)]}
                             for t, slots in off.items() if slots],
        "muted_effect_returns": [mixer[t]["name"] for t in returns]}


def remarks(report: str) -> list[str]:
    """The lines of LYNX's report about what it replaced, left out or wants known."""
    lines, wanted = [], False
    for line in report.splitlines():
        if line and not line.startswith(" "):
            wanted = line.startswith(("Replaced", "Left out", "Worth knowing"))
        elif wanted and line.strip():
            lines.append(line.strip().removeprefix("- "))
    return lines
