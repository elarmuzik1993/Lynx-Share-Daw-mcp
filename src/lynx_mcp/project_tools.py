"""Project, transport, history, channels and low-level access."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from typing import Any, Literal

from . import music
from .client import BLOCKING_FIELDS, LynxError
from .core import Ref, channel_index, edit_with_controls, given, limit, lynx, mixer_index, session, tool
from .render import allowed, lynx_binary, output_path


@tool(reads=True)
def get_project() -> dict:
    """Overview of the open project: tempo, channels, mixer tracks in use, patterns and Playlist. Start here."""
    s = session()
    bar = s["barTicks"]
    routed = {c["mixer"] for c in s["channels"]}
    effects: dict[int, list[str]] = {}
    for device in lynx.call("plugin.inspect")["devices"]:
        if device["target"]["kind"] == "effect":
            effects.setdefault(device["target"]["mixerIndex"], []).append(device["name"])
    patterns = {p["index"]: p["name"] for p in s["patterns"]}
    clips = s["playlist"]
    kinds = ("pattern", "audio", "automation")
    end = max((c["start"] + c["length"] for c in clips), default=0)
    return {
        "name": s["project"]["name"], "path": s["project"]["path"] or None, "unsaved_changes": s["project"]["modified"],
        "bpm": s["bpm"], "time_signature": f"{s['beatsPerBar']}/{s['beatUnit']}", "beats_per_bar": music.beats(bar),
        "playing": s["playing"], "recording": s["recording"], "plays": "song" if s["songMode"] else "pattern",
        "song_length_bars": round(end / bar, 2),
        "channels": [{"index": c["index"], "name": c["name"], "instrument": c["instrument"], "mixer_track": c["mixer"],
                      "volume_db": music.channel_db(c["volume"]), "pan": round(c["pan"], 3), "muted": c["muted"]}
                     for c in s["channels"]],
        "mixer_tracks_in_use": [
            {"index": m["index"], "name": m["name"], "volume_db": music.mixer_db(m["volume"]), "pan": round(m["pan"], 3),
             "muted": m["muted"], "solo": m["solo"], "effects": effects.get(m["index"], [])}
            for m in s["mixer"] if m["index"] == 0 or m["index"] in routed or m["index"] in effects
            or m["name"] != f"Insert {m['index']}"],
        "mixer_track_count": len(s["mixer"]),
        "patterns": [{"index": p["index"], "name": p["name"], "length_beats": music.beats(p["effectiveLengthTicks"]),
                      "notes": p["noteCount"]} for p in s["patterns"]],
        "current_pattern": s["currentPattern"],
        "playlist": [{"clip_id": c["clipId"], "kind": kinds[c["kind"]] if c["kind"] < 3 else "other", "track": c["track"],
                      **({"pattern": patterns.get(c["pattern"])} if c["kind"] == 0 else {}),
                      "start_beat": music.beats(c["start"]), "bar": round(c["start"] / bar + 1, 2),
                      "length_beats": music.beats(c["length"]), "muted": c["muted"]} for c in clips[:300]],
        "playlist_clip_count": len(clips), "can_undo": s["canUndo"], "can_redo": s["canRedo"],
    }


@tool(reads=True)
def get_status() -> dict:
    """Quick check that LYNX is reachable: project name, tempo, whether it plays, and the playback position."""
    s = lynx.call("status")
    return {"connected": True, "lynx_version": s["appVersion"], "project": s["project"]["name"],
            "path": s["project"]["path"] or None, "unsaved_changes": s["project"]["modified"], "bpm": s["bpm"],
            "playing": s["playing"], "recording": s["recording"], "position_beats": music.beats(s["positionTicks"]),
            "position_bar": round(s["positionTicks"] / s["barTicks"] + 1, 2)}


@tool()
def launch_lynx(project_path: str | None = None) -> dict:
    """Start LYNX with its Remote API on, optionally opening a project. Refused while LYNX is already running."""
    try:
        s = lynx.call("status")
        raise ValueError(f"LYNX is already running and connected, with '{s['project']['name']}' open")
    except LynxError:
        pass
    binary = lynx_binary()
    if os.name != "nt" and subprocess.run(["pgrep", "-x", "LYNX"], capture_output=True).returncode == 0:
        raise ValueError("LYNX is already running with its Remote API off. Ask the user to turn on Settings > General > "
                         "'Let other apps on this PC control LYNX (Remote API)'.")
    arguments = [str(binary)] + ([str(allowed(project_path, exists=True))] if project_path else [])
    subprocess.Popen(arguments, env={**os.environ, "LYNX_CONTROL_ENABLED": "1"}, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=sys.platform != "win32")
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        try:
            s = lynx.call("status")
            return {"started": True, "lynx_version": s["appVersion"], "project": s["project"]["name"]}
        except LynxError:
            time.sleep(0.4)
    raise LynxError("LYNX was started but its Remote API did not answer within 40 seconds")


@tool()
def set_project(bpm: float | None = None, beats_per_bar: int | None = None, beat_unit: Literal[2, 4, 8, 16] | None = None,
                swing: float | None = None, title: str | None = None, author: str | None = None, genre: str | None = None,
                comments: str | None = None, play_mode: Literal["song", "pattern"] | None = None) -> dict:
    """Change tempo, time signature, swing (0-1), song information, or whether Play plays the song or one pattern."""
    if bpm is not None:
        limit(bpm, 10, 999, "bpm")
    if beats_per_bar is not None:
        limit(beats_per_bar, 1, 32, "beats_per_bar")
    if swing is not None:
        limit(swing, 0, 1, "swing")
    info = given(title=title, author=author, genre=genre, comments=comments)
    root = given(bpm=bpm, beatsPerBar=beats_per_bar, beatUnit=beat_unit, swing=swing, mode=play_mode)
    if not info and not root:
        raise ValueError("Give at least one thing to change")

    def change(d: dict) -> None:
        for key, value in root.items():
            if (key == "swing" and value == 0) or (key == "beatUnit" and value == 4):
                d.pop(key, None)  # LYNX leaves its defaults out of the file
            else:
                d[key] = value
        if info:
            merged = {**d.get("info", {}), **info}
            d["info"] = {k: v for k, v in merged.items() if v != ""}
            if not d["info"]:
                del d["info"]
    if list(root) == ["bpm"] and not info:
        lynx.write("tempo.set", {"bpm": bpm})
        refused = {}
    else:
        refused = edit_with_controls(change, "tempo.set", given(bpm=bpm))
    s = lynx.call("status")
    return {"bpm": s["bpm"], "time_signature": f"{s['beatsPerBar']}/{s['beatUnit']}",
            "plays": "song" if s["songMode"] else "pattern", **(refused or {**info, **given(swing=swing)})}


@tool()
def play(mode: Literal["song", "pattern"] | None = None, pattern: Ref | None = None) -> dict:
    """Start playback. mode or pattern first switch what plays (that switch is an undo step of its own)."""
    if pattern is not None:
        mode = mode or "pattern"
    if mode or pattern is not None:
        from .core import pattern_index
        state = session()
        index = pattern_index(pattern, state) if pattern is not None else state["currentPattern"]
        if state["songMode"] != (mode == "song") or state["currentPattern"] != index:
            if state["playing"]:
                lynx.call("transport.stop", write=True)
            lynx.edit_document(lambda d: d.update({"mode": mode, "currentPattern": index}))
    return lynx.write("transport.play", {})


@tool()
def stop() -> dict:
    """Stop playback (and recording). Most edits need this first. The playhead stays, so play carries on from there."""
    return lynx.call("transport.stop", write=True)


@tool()
def undo(steps: int = 1) -> dict:
    """Undo the last steps in LYNX. They may include the user's own edits, so undo only what you just did."""
    return _history("history.undo", steps)


@tool()
def redo(steps: int = 1) -> dict:
    """Redo steps that were undone."""
    return _history("history.redo", steps)


def _history(op: str, steps: int) -> dict:
    limit(steps, 1, 50, "steps")
    done, result = 0, {}
    for _ in range(steps):
        result = lynx.write(op, {})
        if not result["changed"]:
            break
        done += 1
    return {"steps": done, "can_undo": result["canUndo"], "can_redo": result["canRedo"]}


@tool(reads=True)
def get_changes(since_revision: int) -> dict:
    """What changed in the project since a revision number, such as edits the user made meanwhile."""
    return lynx.call("changes", {"fromRevision": since_revision})


@tool()
def save_project_copy(path: str, overwrite: bool = False, editable: bool = False) -> dict:
    """Write a copy of the open project to a new .lynx file. It does not save the open project itself: the user does that in LYNX.

    editable=true is for a project whose edits LYNX refuses, such as an FL Studio import: it leaves out the fields that cause
    it. Automation in the copy then follows LYNX's timing instead of FL Studio's, a very small difference. The user opens the copy.
    """
    target = output_path(path, overwrite, {".lynx"})
    if (current := lynx.call("status")["project"]["path"]) and allowed_same(current, target):
        raise ValueError("That is the project open in LYNX. Ask the user to save it there, or choose another name.")
    document, _ = lynx.read_document()
    left_out = [name for name in BLOCKING_FIELDS if editable and document.pop(name, None) is not None]
    target.write_text(json.dumps(document), encoding="utf-8")
    return {"saved_copy": str(target), "bytes": target.stat().st_size, **({"left_out": left_out} if editable else {})}


def allowed_same(current: str, target) -> bool:
    return target.exists() and os.path.exists(current) and os.path.samefile(current, target)


# --- channels ---------------------------------------------------------------------------------------------------

def catalog(op: str, field: str, ident: str, query: str | None, native_only: bool) -> list[dict]:
    found, offset = [], 0
    while True:
        page = lynx.call(op, {**given(query=query), "offset": offset, "limit": 512})
        found += page[field]
        if "nextOffset" not in page:
            break
        offset = page["nextOffset"]
    return [{"id": item[ident], **{k: v for k, v in item.items() if k != ident}} for item in found
            if not native_only or item["type"] == "native"]


def choose(items: list[dict], wanted: str, what: str) -> dict:
    """One catalog entry by id or name. A built-in wins over a plugin of the same name, then VST3 over other formats."""
    for item in items:
        if item["id"] == wanted:
            return item
    matches = [i for i in items if i["name"].lower() == wanted.lower()]
    if not matches:
        matches = [i for i in items if wanted.lower() in i["name"].lower()]
        if len({m["name"] for m in matches}) > 1:
            raise ValueError(f"Several {what}s match '{wanted}': {', '.join(sorted({m['name'] for m in matches})[:20])}")
    if not matches:
        raise ValueError(f"No {what} is called '{wanted}'. Search with list_{what}s.")
    return min(matches, key=lambda i: (i["type"] != "native", i.get("format") != "VST3", i.get("format") != "CLAP"))


@tool(reads=True)
def list_instruments(query: str | None = None, builtin_only: bool = False) -> dict:
    """Instruments that add_channel can use: LYNX's own and the installed plugins. query searches name and maker."""
    items = catalog("instrument.catalog", "instruments", "instrumentId", query, builtin_only)
    return {"count": len(items), "instruments": [{k: v for k, v in i.items() if k != "available" or not v} for i in items[:300]]}


@tool()
def add_channel(instrument: str, name: str | None = None, mixer_track: Ref | None = None) -> dict:
    """Add an instrument to the Channel Rack, by the name or id from list_instruments. mixer_track is where it plays."""
    item = choose(catalog("instrument.catalog", "instruments", "instrumentId", None, False), instrument, "instrument")
    arguments = given(instrumentId=item["id"], name=name)
    if mixer_track is not None:
        arguments["mixerIndex"] = mixer_index(mixer_track)
    result = lynx.write("channel.create", arguments)
    return {"index": result["channelIndex"], "name": result["name"], "instrument": item["name"], "mixer_track": result["mixerIndex"]}


@tool()
def replace_instrument(channel: Ref, instrument: str, name: str | None = None) -> dict:
    """Swap a channel's instrument, keeping its notes, level and mixer track."""
    item = choose(catalog("instrument.catalog", "instruments", "instrumentId", None, False), instrument, "instrument")
    result = lynx.write("instrument.replace", {"channelIndex": channel_index(channel), "instrumentId": item["id"], **given(name=name)})
    return {"index": result["channelIndex"], "name": result["name"], "instrument": item["name"], "mixer_track": result["mixerIndex"]}


@tool()
def set_channel(channel: Ref, volume_db: float | None = None, pan: float | None = None, muted: bool | None = None,
                name: str | None = None, mixer_track: Ref | None = None) -> dict:
    """Change a channel: volume (dB, at most 0), pan (-1 left to 1 right), mute, name, or the mixer track it plays through."""
    state = session()
    index = channel_index(channel, state)
    if pan is not None:
        limit(pan, -1, 1, "pan")
    levels = given(volume=None if volume_db is None else music.channel_position(volume_db), pan=pan, muted=muted)
    rest = given(name=name, mixer=None if mixer_track is None else mixer_index(mixer_track, state))
    if not levels and not rest:
        raise ValueError("Give at least one thing to change")
    if rest:
        uid = state["channels"][index]["channelId"]

        def change(d: dict) -> None:
            target = next((c for c in d["channels"] if c.get("uid") == uid), None)
            if target is None:
                raise LynxError("The channel is gone; read the project again")
            target.update({**levels, **rest})
        refused = edit_with_controls(change, "channel.set", {"index": index, **levels} if levels else {})
    else:
        lynx.write("channel.set", {"index": index, **levels})
        refused = {}
    now = session()["channels"][index]
    return {"index": index, "name": now["name"], "volume_db": music.channel_db(now["volume"]), "pan": round(now["pan"], 3),
            "muted": now["muted"], "mixer_track": now["mixer"], **refused}


# --- low-level access -------------------------------------------------------------------------------------------

def _resolve(document: Any, path: str) -> Any:
    for part in [p.replace("~1", "/").replace("~0", "~") for p in path.split("/")[1:]] if path else []:
        try:
            document = document[int(part)] if isinstance(document, list) else document[part]
        except (KeyError, IndexError, ValueError, TypeError):
            raise ValueError(f"There is nothing at '{path}'") from None
    return document


@tool(reads=True)
def read_project_json(path: str = "", max_characters: int = 20000) -> dict:
    """Read any part of the project's raw data by JSON Pointer, e.g. /mixer/3 or /automations. "" lists the top level."""
    document, _ = lynx.read_document()
    value = _resolve(document, path)
    if path == "":
        return {"path": "", "contents": {k: f"{type(v).__name__}[{len(v)}]" if isinstance(v, (list, dict)) else v
                                         for k, v in document.items()}}
    text = json.dumps(value)
    if len(text) > max_characters:
        inside = list(value)[:100] if isinstance(value, dict) else len(value) if isinstance(value, list) else None
        return {"path": path, "too_long": len(text), "contains": inside, "start": text[:max_characters]}
    return {"path": path, "value": value}


@tool(destructive=True)
def edit_project_json(patch: list[dict]) -> dict:
    """Change raw project data with JSON Patch operations (add, replace, remove, test), as one undo step.

    For what no other tool covers. LYNX checks the whole result and refuses anything invalid. Channels, patterns and
    mixer tracks are referred to by position, so removing one means updating every index that points past it. Begin with
    a test operation on what you read, so that the edit is refused if the user changed it meanwhile.
    """
    if not 1 <= len(patch) <= 128:
        raise ValueError("Give 1 to 128 operations")
    result = lynx.patch_document(patch)
    return {"changed": result["changed"], "operations": result["operationCount"]}
