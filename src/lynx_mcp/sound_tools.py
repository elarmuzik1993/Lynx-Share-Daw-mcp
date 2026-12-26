"""Sounds: LYNX's own synth, arpeggiators, and samples from disk."""
from __future__ import annotations

import json
import os
import sys
import time
import wave
from pathlib import Path
from typing import Literal, TypedDict

from typing_extensions import NotRequired

from . import music
from .core import Ref, channel_index, given, limit, lynx, mixer_index, session, tool
from .render import allowed, output_path

Wave = Literal["sine", "triangle", "saw", "square", "noise"]
WAVES = ["sine", "triangle", "saw", "square", "noise", "spectral"]
FILTERS = ["lowpass", "bandpass", "highpass", "notch"]


class Oscillator(TypedDict):
    """octave -3 to 3, semitones -11 to 11, detune -100 to 100 cents, level 0-1, pan -1 to 1."""
    wave: Wave
    octave: NotRequired[int]
    semitones: NotRequired[int]
    detune: NotRequired[float]
    level: NotRequired[float]
    pan: NotRequired[float]


def _osc(shape: str, octave: int = 0, detune: float = 0.0, level: float = 1.0, semitones: int = 0, pan: float = 0.0) -> list:
    return [WAVES.index(shape), octave, float(detune), float(level), semitones, float(pan)]


SILENT = _osc("saw", level=0.0)
DEFAULTS = {"osc": [_osc("saw"), SILENT, SILENT], "adsr": [0.005, 0.3, 1.0, 0.25], "filter": [2500.0, 0.0, 0]}
# Starting points. Each replaces the oscillators, envelope, filter and the extras it names.
PRESETS: dict[str, dict] = {
    "init": {},
    "bass": {"osc": [_osc("saw", -1), _osc("square", -1, 6, 0.6), _osc("sine", -2, 0, 0.8)], "adsr": [0.003, 0.25, 0.7, 0.08],
             "filter": [650.0, 0.25, 0], "mono": True},
    "sub": {"osc": [_osc("sine", -1), SILENT, SILENT], "adsr": [0.005, 0.2, 1.0, 0.08], "filter": [400.0, 0.0, 0], "mono": True},
    "pluck": {"osc": [_osc("saw"), _osc("square", 0, 7, 0.5), SILENT], "adsr": [0.002, 0.22, 0.0, 0.18], "filter": [3200.0, 0.15, 0]},
    "pad": {"osc": [_osc("saw", 0, -9, 0.6, pan=-0.5), _osc("saw", 0, 9, 0.6, pan=0.5), _osc("triangle", -1, 0, 0.5)],
            "adsr": [0.6, 1.0, 0.8, 1.4], "filter": [1600.0, 0.1, 0], "chorus": 1},
    "lead": {"osc": [_osc("saw", 0, -6, 0.8), _osc("saw", 0, 6, 0.8), _osc("square", -1, 0, 0.4)], "adsr": [0.005, 0.3, 0.8, 0.15],
             "filter": [5500.0, 0.2, 0], "mono": True, "porta": True, "vibratoCents": 8.0},
    "organ": {"osc": [_osc("sine"), _osc("sine", 1, 0, 0.5), _osc("sine", 2, 0, 0.3)], "adsr": [0.005, 0.1, 1.0, 0.05],
              "filter": [8000.0, 0.0, 0]},
}


def _described(settings: dict) -> dict:
    adsr, cutoff = settings["adsr"], settings["filter"]
    return {
        "oscillators": [{"wave": WAVES[o[0]], "octave": o[1], "detune": round(o[2], 2), "level": round(o[3], 3), "semitones": o[4],
                         "pan": round(o[5], 3)} for o in settings["osc"] if o[3] > 0],
        **{name: round(v, 4) for name, v in zip(("attack", "decay", "sustain", "release"), adsr)},
        "cutoff_hz": round(cutoff[0], 1), "resonance": round(cutoff[1], 3), "filter": FILTERS[cutoff[2]],
        "chorus": settings.get("chorus", 0), "vibrato_cents": round(settings.get("vibratoCents", 0.0), 2),
        "mono": settings.get("mono", False), "glide_beats": round(settings.get("portaTime", 0.125), 4) if settings.get("porta") else 0,
    }


@tool()
def shape_synth(channel: Ref, preset: Literal["init", "bass", "sub", "pluck", "pad", "lead", "organ"] | None = None,
                oscillators: list[Oscillator] | None = None, attack: float | None = None, decay: float | None = None,
                sustain: float | None = None, release: float | None = None, cutoff_hz: float | None = None, resonance: float | None = None,
                filter: Literal["lowpass", "bandpass", "highpass", "notch"] | None = None, chorus: Literal[0, 1, 2, 3] | None = None,
                vibrato_cents: float | None = None, mono: bool | None = None, glide_beats: float | None = None) -> dict:
    """Design the sound of a channel that plays LYNX's own "Synth": up to 3 oscillators, envelope, filter and extras.

    preset is a starting point that the other values then adjust. attack, decay and release are in seconds; sustain and
    resonance 0-1. With no values it only reports the present sound. For plugins use set_parameters.
    """
    for name, value, low, high in (("attack", attack, 0, 10), ("decay", decay, 0, 10), ("sustain", sustain, 0, 1), ("release", release, 0, 10),
                                   ("cutoff_hz", cutoff_hz, 20, 20000), ("resonance", resonance, 0, 1), ("vibrato_cents", vibrato_cents, 0, 100),
                                   ("glide_beats", glide_beats, 0, 8)):
        if value is not None:
            limit(value, low, high, name)
    if oscillators is not None and not 1 <= len(oscillators) <= 3:
        raise ValueError("Give 1 to 3 oscillators")
    state = session()
    index = channel_index(channel, state)
    uid, name = state["channels"][index]["channelId"], state["channels"][index]["name"]
    asked = any(v is not None for v in (preset, oscillators, attack, decay, sustain, release, cutoff_hz, resonance, filter, chorus,
                                        vibrato_cents, mono, glide_beats))

    def change(d: dict) -> dict:
        c = next((c for c in d["channels"] if c.get("uid") == uid), None)
        if c is None or c["instrument"] != "synth":
            raise ValueError(f"'{name}' does not play LYNX's Synth; add one with add_channel(\"Synth\")")
        s = {**DEFAULTS, **c.get("synthSettings", {})}
        if not asked:
            return _described(s)
        if preset is not None:
            s = {**DEFAULTS, **PRESETS[preset]}
        if oscillators is not None:
            made = [_osc(o["wave"], int(limit(o.get("octave", 0), -3, 3, "octave")), limit(o.get("detune", 0), -100, 100, "detune"),
                         limit(o.get("level", 1), 0, 1, "level"), int(limit(o.get("semitones", 0), -11, 11, "semitones")),
                         limit(o.get("pan", 0), -1, 1, "pan")) for o in oscillators]
            s["osc"] = made + [SILENT] * (3 - len(made))
        s["adsr"] = [float(old if new is None else new) for old, new in zip(s["adsr"], (attack, decay, sustain, release))]
        s["filter"] = [float(s["filter"][0] if cutoff_hz is None else cutoff_hz), float(s["filter"][1] if resonance is None else resonance),
                       s["filter"][2] if filter is None else FILTERS.index(filter)]
        s |= given(chorus=chorus, vibratoCents=None if vibrato_cents is None else float(vibrato_cents), mono=mono)
        if glide_beats is not None:
            s |= {"porta": glide_beats > 0, "portaTime": float(glide_beats) or 0.125}
        for key, default in (("chorus", 0), ("vibratoCents", 0.0), ("mono", False), ("porta", False), ("portaTime", 0.125)):
            if s.get(key) == default:  # LYNX leaves a default out of the file, and the whole block when nothing is set
                del s[key]
        c.pop("synthSettings", None)
        if s != DEFAULTS:
            c["synthSettings"] = s
        return _described(s)
    return {"channel": name, **lynx.edit_document(change)}


DIRECTIONS = {"off": 0, "up": 1, "down": 2, "up_down": 3, "random": 4}


@tool()
def set_arpeggiator(channel: Ref, direction: Literal["off", "up", "down", "up_down", "random"], octaves: int = 1, step: float = 0.25,
                    gate: float = 0.5, slide: bool = False) -> dict:
    """Give a channel an arpeggiator, so held chords play as patterns. step is in beats (0.25 = 16ths); gate is note length, as a share of it."""
    limit(octaves, 1, 4, "octaves")
    limit(step, 1 / 48, 4, "step")
    limit(gate, 0.05, 2.5, "gate")
    state = session()
    index = channel_index(channel, state)
    uid = state["channels"][index]["channelId"]

    def change(d: dict) -> None:
        c = next((c for c in d["channels"] if c.get("uid") == uid), None)
        if c is None:
            raise ValueError("The channel is gone; read the project again")
        c.pop("arp", None)
        c.pop("arpFl", None)
        if direction != "off":
            c["arp"] = [DIRECTIONS[direction], octaves, float(step), float(gate), 1]
            c["arpFl"] = {"chord": [], "chordSustain": True, "slide": slide, "octaveRepeat": 1}
    lynx.edit_document(change)
    return {"channel": state["channels"][index]["name"], "arpeggiator": direction,
            **({} if direction == "off" else {"octaves": octaves, "step": step, "gate": gate, "slide": slide})}


# --- samples ----------------------------------------------------------------------------------------------------

SOUNDS = {".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg", ".wv", ".m4a"}


def sound_folders() -> list[Path]:
    home = Path.home()
    named = [Path(p).expanduser() for p in os.environ.get("LYNX_MCP_SOUND_PATHS", "").split(os.pathsep) if p]
    usual = [home / "Music", home / "Documents/Image-Line", home / "Samples"]
    if sys.platform == "darwin":
        usual += sorted(Path("/Applications").glob("FL Studio*.app/Contents/Resources/FL/Data/Patches"), reverse=True)[:1]
    elif os.name == "nt":
        usual += sorted(Path(os.environ.get("ProgramFiles", "C:/Program Files")).glob("Image-Line/FL Studio*/Data/Patches"), reverse=True)[:1]
    return [f for f in named + usual if f.is_dir()]


@tool(reads=True)
def find_sounds(query: str, folder: str | None = None, max_results: int = 40) -> dict:
    """Search sample files on disk by words in the name or folder; | means or, e.g. "808 kick" or "snare|clap tight".

    Looks in ~/Music, FL Studio's packs and LYNX_MCP_SOUND_PATHS, or only in folder. Use add_samples to put them in a project.
    """
    words = [[part for part in word.split("|") if part] for word in query.lower().split()]
    if not any(words):
        raise ValueError("Give at least one word to look for")
    if folder is not None:
        where = [allowed(folder)]
        if not where[0].is_dir():
            raise ValueError(f"There is no folder at {where[0]}")
    else:
        where = []
        for place in sound_folders():
            try:
                where.append(allowed(str(place)))
            except ValueError:
                continue  # outside LYNX_MCP_ALLOWED_PATHS
    found: list[tuple[int, int, Path]] = []
    looked, complete, until = 0, True, time.monotonic() + 15
    for root in where:
        for here, folders, files in os.walk(root):
            folders[:] = sorted(f for f in folders if not f.startswith(".") and not f.endswith((".app", ".bundle", ".logicx", ".band")))
            if time.monotonic() > until:
                complete = False
                break
            inside = str(Path(here).relative_to(root)).lower()
            for file in files:
                if os.path.splitext(file)[1].lower() not in SOUNDS or file.startswith("."):
                    continue
                looked += 1
                name = file.lower()
                if all(any(p in name or p in inside for p in word) for word in words if word):
                    in_folder_only = sum(not any(p in name for p in word) for word in words if word)
                    found.append((in_folder_only, len(name), Path(here) / file))
    found.sort(key=lambda item: (item[0], item[1], str(item[2])))
    return {"found": len(found), "searched_files": looked, **({} if complete else {"note": "Stopped after 15 seconds; narrow it with folder"}),
            "folders": [str(w) for w in where], "sounds": [str(path) for _, _, path in found[:max(1, min(max_results, 200))]]}


class SampleIn(TypedDict):
    """A sample file. With at (a beat) it becomes an audio clip in the Playlist; without, a channel that notes can play."""
    path: str
    name: NotRequired[str]
    mixer_track: NotRequired[int | str]
    at: NotRequired[float]
    playlist_track: NotRequired[int]


def _seconds(path: Path) -> float | None:
    try:
        with wave.open(str(path)) as sound:
            return sound.getnframes() / sound.getframerate()
    except (wave.Error, EOFError, ZeroDivisionError):
        return _wav_seconds(path)


def _wav_seconds(path: Path) -> float | None:
    """For WAV files that Python's reader refuses, such as 32-bit float."""
    data = path.open("rb").read(1 << 16)
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    at, rate = 12, 0
    while at + 8 <= len(data):
        size = int.from_bytes(data[at + 4:at + 8], "little")
        if data[at:at + 4] == b"fmt ":
            rate = int.from_bytes(data[at + 16:at + 20], "little")
        elif data[at:at + 4] == b"data":
            return min(size, path.stat().st_size - at - 8) / rate if rate else None
        at += 8 + size + size % 2
    return None


def place_samples(document: dict, samples: list[dict]) -> list[dict]:
    """Add sampler channels and audio clips to a project copy."""
    used = {c.get("mixer") for c in document["channels"]} | {s[0] for m in document["mixer"] for s in m.get("sends", [])}
    free = [i for i, m in enumerate(document["mixer"]) if i and i not in used and m["name"] == f"Insert {i}" and not m.get("effects")]
    engine = max((c.get("engineRev", 0) for c in document["channels"]), default=0)
    lane = max((clip[1] for clip in document.get("playlist", [])), default=-1) + 1
    made = []
    for sample in samples:
        path = allowed(sample["path"], exists=True)
        if path.suffix.lower() not in SOUNDS:
            raise ValueError(f"{path.name} is not an audio file LYNX loads ({', '.join(sorted(SOUNDS))})")
        track = mixer_index(sample["mixer_track"], document) if "mixer_track" in sample else free.pop(0) if free else 0
        clip = "at" in sample
        channel = {"name": sample.get("name") or path.stem, "instrument": "audioClip" if clip else "sampler", "volume": 0.78, "pan": 0.0,
                   "muted": False, "sample": str(path), "mixer": track}
        if engine:
            channel["engineRev"] = engine
        document["channels"].append(channel)
        index = len(document["channels"]) - 1
        row = {"channel": channel["name"], "index": index, "mixer_track": track}
        if clip:
            seconds = _seconds(path)
            if seconds is None:
                raise ValueError(f"The length of {path.name} is not known, so it cannot be placed; add it without at, or use a WAV file")
            length = max(1, music.ticks(seconds * document["bpm"] / 60))
            row |= {"at": sample["at"], "length_beats": music.beats(length), "playlist_track": sample.get("playlist_track", lane)}
            document.setdefault("playlist", []).append(
                [0, int(limit(row["playlist_track"], 0, 499, "playlist_track")), music.ticks(limit(sample["at"], 0, 100000, "at")), length, 0, 1, index])
            lane = max(lane, row["playlist_track"] + 1)
        made.append(row)
    return made


@tool()
def add_samples(samples: list[SampleIn], save_as: str, overwrite: bool = False) -> dict:
    """Put sample files into a copy of the open project, saved as a new .lynx file for the user to open in LYNX.

    LYNX does not let other apps bring new files into the open project, so this one stays as it is. Once the copy is
    open, its samples play like any channel: write_notes, write_drums, place_audio and so on.
    """
    if not 1 <= len(samples) <= 100:
        raise ValueError("Give 1 to 100 samples")
    target = output_path(save_as, overwrite, {".lynx"})
    current = lynx.call("status")["project"]["path"]
    if current and target.exists() and os.path.exists(current) and os.path.samefile(current, target):
        raise ValueError("That is the project open in LYNX; choose another name")
    document, _ = lynx.read_document()
    made = place_samples(document, samples)
    target.write_text(json.dumps(document), encoding="utf-8")
    return {"saved_copy": str(target), "added": made,
            "next": "Ask the user to open this file in LYNX (File > Open), and to save the present project first if it has changes to keep."}
