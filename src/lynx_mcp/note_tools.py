"""Patterns and notes."""
from __future__ import annotations

import random
from typing import Callable, Literal

from typing_extensions import NotRequired, TypedDict

from . import harmony, music
from .core import Ref, channel_index, given, limit, lynx, pattern_index, session, tool


class NoteIn(TypedDict):
    """key: a number or a name such as "C4" (middle C, 60). start and length in beats. velocity 0-1, default 0.8."""
    key: int | str
    start: float
    length: float
    velocity: NotRequired[float]
    pan: NotRequired[float]


def make_note(channel: int, key: int, start: float, length: float, velocity: float = 0.8, pan: float = 0.0) -> dict:
    if start < 0 or length <= 0:
        raise ValueError("A note's start must be 0 or more and its length more than 0")
    return {"start": music.ticks(start), "length": max(1, music.ticks(length)), "channel": channel, "key": key,
            "velocity": limit(velocity, 0, 1, "velocity"), "pan": limit(pan, -1, 1, "pan"), "muted": False, "finePitch": 0.0,
            "slide": False, "porta": False, "release": 0.5, "modX": 0.5, "modY": 0.5, "colour": 0, "group": 0,
            "chance": 1.0, "velocityRange": 0.0, "chanceGroup": 0, "chanceOne": False,
            "expression": {"pitch": [], "timbre": [], "pressure": []}}


@tool()
def add_pattern(name: str | None = None, length_bars: int | None = None) -> dict:
    """Create an empty pattern. Without length_bars it grows with its notes."""
    ticks = None if length_bars is None else length_bars * lynx.call("status")["barTicks"]
    result = lynx.write("pattern.create", given(name=name, lengthTicks=ticks))
    return {"index": result["index"], "name": result["name"], "length_beats": music.beats(result["effectiveLengthTicks"])}


@tool()
def clone_pattern(pattern: Ref, name: str | None = None) -> dict:
    """Copy a pattern with all its notes, for a variation. The copy lands right after it, so later indexes move by one."""
    result = lynx.write("pattern.clone", {"index": pattern_index(pattern), **given(name=name)})
    return {"index": result["index"], "name": result["name"]}


@tool()
def set_pattern(pattern: Ref, name: str | None = None, length_bars: int | None = None) -> dict:
    """Rename a pattern or fix its length in bars (0 = follow its notes)."""
    ticks = None if length_bars is None else length_bars * lynx.call("status")["barTicks"]
    result = lynx.write("pattern.set", {"index": pattern_index(pattern), **given(name=name, lengthTicks=ticks)})
    return {"index": result["index"], "name": result["name"], "length_beats": music.beats(result["effectiveLengthTicks"])}


@tool(reads=True)
def get_notes(pattern: Ref, channel: Ref | None = None, start: float = 0, end: float | None = None, max_notes: int = 500) -> dict:
    """Notes of a pattern, optionally of one channel or a range in beats."""
    state = session()
    index = pattern_index(pattern, state)
    wanted = None if channel is None else channel_index(channel, state)
    notes, _ = lynx.read_notes(index)
    chosen = [n for n in notes if _inside(n, wanted, start, end)]
    names = [c["name"] for c in state["channels"]]
    return {"pattern": state["patterns"][index]["name"], "count": len(chosen), "notes": [
        {"channel": names[n["channel"]], "key": n["key"], "name": music.note_name(n["key"]), "start": music.beats(n["start"]),
         "length": music.beats(n["length"]), "velocity": round(n["velocity"], 3), **({"muted": True} if n["muted"] else {})}
        for n in chosen[:max_notes]]}


def _inside(note: dict, channel: int | None, start: float, end: float | None) -> bool:
    return ((channel is None or note["channel"] == channel) and note["start"] >= music.ticks(start)
            and (end is None or note["start"] < music.ticks(end)))


@tool()
def write_notes(pattern: Ref, channel: Ref, notes: list[NoteIn], replace: bool = False) -> dict:
    """Write notes for one channel into a pattern. replace=true first removes that channel's notes; other channels stay."""
    state = session()
    index, target = pattern_index(pattern, state), channel_index(channel, state)
    made = [make_note(target, music.key_number(n["key"]), n["start"], n["length"], n.get("velocity", 0.8), n.get("pan", 0.0))
            for n in notes]
    return _add(index, target, made, replace)


def _add(pattern: int, channel: int, made: list[dict], replace: bool) -> dict:
    def change(existing: list[dict]):
        kept = [n for n in existing if not (replace and n["channel"] == channel)]
        return kept + made, {"added": len(made), "removed": len(existing) - len(kept), "notes_in_pattern": len(kept) + len(made)}
    return lynx.edit_notes(pattern, change)


@tool(destructive=True)
def delete_notes(pattern: Ref, channel: Ref | None = None, start: float = 0, end: float | None = None, keys: list[int | str] | None = None) -> dict:
    """Delete notes from a pattern, narrowed by channel, range in beats, or keys. Without filters it empties the pattern."""
    state = session()
    index = pattern_index(pattern, state)
    wanted = None if channel is None else channel_index(channel, state)
    numbers = None if keys is None else {music.key_number(k) for k in keys}

    def change(existing: list[dict]):
        kept = [n for n in existing if not (_inside(n, wanted, start, end) and (numbers is None or n["key"] in numbers))]
        return kept, {"deleted": len(existing) - len(kept), "notes_in_pattern": len(kept)}
    return lynx.edit_notes(index, change)


@tool()
def write_drums(pattern: Ref, lanes: dict[str, str], step: float = 0.25, repeat: int = 1, replace: bool = True) -> dict:
    """Write a drum pattern as step strings, one lane per channel, e.g. {"Kick": "x---x---x---x---", "Hat": "o-x-o-x-"}.

    x = hit, X = accent, o = ghost, - or . = rest; spaces and | are ignored. step is in beats (0.25 = 16ths).
    A lane may name a key for kits: "FPC:36". replace clears the named channels first.
    """
    levels = {"x": 0.8, "X": 1.0, "o": 0.45}
    limit(repeat, 1, 64, "repeat")
    state = session()
    index, made = pattern_index(pattern, state), []
    for lane, text in lanes.items():
        name, _, key = lane.rpartition(":")
        try:
            channel, number = channel_index(lane, state), 60
        except ValueError:
            if not name:
                raise
            channel, number = channel_index(name, state), music.key_number(key)
        steps = [c for c in text if c not in " |"]
        if bad := set(steps) - set(levels) - {"-", "."}:
            raise ValueError(f"Lane '{lane}' has unknown characters: {' '.join(sorted(bad))}")
        for turn in range(repeat):
            for i, mark in enumerate(steps):
                if mark in levels:
                    made.append(make_note(channel, number, (turn * len(steps) + i) * step, step, levels[mark]))
    touched = {n["channel"] for n in made}

    def change(existing: list[dict]):
        kept = [n for n in existing if not (replace and n["channel"] in touched)]
        return kept + made, {"added": len(made), "removed": len(existing) - len(kept)}
    return lynx.edit_notes(index, change)


@tool()
def write_chords(pattern: Ref, channel: Ref, chords: list[str], beats_each: float = 4, start: float = 0, octave: int = 4,
                 velocity: float = 0.7, style: Literal["held", "arpeggio_up", "arpeggio_down", "stabs"] = "held",
                 step: float = 0.5, replace: bool = False) -> dict:
    """Write a chord progression such as ["Am7", "Fmaj7", "C", "G/B"], voiced so that each chord moves smoothly to the next.

    step (beats) is the note spacing for arpeggios and stabs.
    """
    state = session()
    index, target = pattern_index(pattern, state), channel_index(channel, state)
    limit(beats_each, 0.25, 64, "beats_each")
    limit(step, 0.0625, beats_each, "step")
    voiced = music.voice_chords(chords, octave)
    made = []
    for i, keys in enumerate(voiced):
        at = start + i * beats_each
        if style == "held":
            made += [make_note(target, k, at, beats_each, velocity) for k in keys]
            continue
        order = sorted(keys, reverse=style == "arpeggio_down")
        for n in range(int(beats_each / step + 1e-9)):
            played = keys if style == "stabs" else [order[n % len(order)]]
            made += [make_note(target, k, at + n * step, step * (0.5 if style == "stabs" else 1), velocity) for k in played]
    result = _add(index, target, made, replace)
    return {**result, "voicings": [{"chord": c, "notes": [music.note_name(k) for k in keys]} for c, keys in zip(chords, voiced)]}


@tool()
def transform_notes(pattern: Ref, channel: Ref | None = None, start: float = 0, end: float | None = None,
                    transpose: int = 0, shift_beats: float = 0, velocity_scale: float | None = None,
                    velocity_from: float | None = None, velocity_to: float | None = None, length_scale: float | None = None,
                    legato: bool = False, snap_to_scale: str | None = None) -> dict:
    """Rework existing notes: transpose (semitones), move, change length, or join them (legato).

    velocity_scale multiplies velocities; velocity_from and velocity_to (0-1) ramp them across the range.
    snap_to_scale moves stray notes into a key, e.g. "A minor" or "F# dorian". Slides and expression are kept.
    """
    classes = None
    if snap_to_scale:
        root, _, scale = snap_to_scale.strip().partition(" ")
        classes = music.scale_classes(root, scale or "major")
    if (velocity_from is None) != (velocity_to is None):
        raise ValueError("Give both velocity_from and velocity_to")

    def rework(chosen: list[dict]) -> None:
        first, last = min(n["start"] for n in chosen), max(n["start"] for n in chosen)
        starts: dict[int, list[int]] = {}
        for n in chosen:
            starts.setdefault(n["channel"], []).append(n["start"])
        for n in chosen:
            if legato:
                later = [s for s in starts[n["channel"]] if s > n["start"]]
                if later:
                    n["length"] = min(later) - n["start"]
            if length_scale is not None:
                n["length"] = max(1, round(n["length"] * limit(length_scale, 0.01, 100, "length_scale")))
            if velocity_from is not None:
                along = (n["start"] - first) / (last - first) if last > first else 0
                n["velocity"] = limit(velocity_from, 0, 1, "velocity_from") * (1 - along) + limit(velocity_to, 0, 1, "velocity_to") * along
            if velocity_scale is not None:
                n["velocity"] = min(1.0, max(0.0, n["velocity"] * velocity_scale))
            key = n["key"] + transpose
            if classes is not None:
                key = music.nearest_in_scale(key, classes)
            if not 0 <= key <= 127:
                raise ValueError(f"Transposing takes {music.note_name(n['key'])} outside the playable range")
            n["key"] = key
            n["start"] += music.ticks(shift_beats)
            if n["start"] < 0:
                raise ValueError("Moving takes a note before the pattern's start")
    return _rework(pattern, channel, start, end, rework)


@tool()
def quantize_notes(pattern: Ref, grid: float = 0.25, strength: float = 1.0, swing: float = 0.0, channel: Ref | None = None,
                   start: float = 0, end: float | None = None) -> dict:
    """Pull note starts to a grid (beats: 0.25 = 16ths, 1/3 = triplet 8ths). strength 0-1 keeps some feel; swing 0-1 delays every second step."""
    limit(grid, 0.03, 16, "grid")
    limit(strength, 0, 1, "strength")
    limit(swing, 0, 1, "swing")

    def rework(chosen: list[dict]) -> None:
        size = grid * music.PPQ
        for n in chosen:
            step = round(n["start"] / size)
            goal = step * size + (size * swing / 3 if step % 2 else 0)
            n["start"] = max(0, round(n["start"] + (goal - n["start"]) * strength))
    return _rework(pattern, channel, start, end, rework)


@tool()
def humanize_notes(pattern: Ref, timing_ms: float = 8, velocity: float = 0.06, channel: Ref | None = None, start: float = 0,
                   end: float | None = None, seed: int | None = None) -> dict:
    """Add small random timing (milliseconds) and velocity (0-1) differences so a part sounds played."""
    limit(timing_ms, 0, 100, "timing_ms")
    limit(velocity, 0, 0.5, "velocity")
    bpm = lynx.call("status")["bpm"]
    chance = random.Random(seed)
    drawn: dict[int, tuple[float, float]] = {}

    def rework(chosen: list[dict]) -> None:
        for i, n in enumerate(chosen):
            time, level = drawn.setdefault(i, (max(-2, min(2, chance.gauss(0, 1))) / 2, max(-2, min(2, chance.gauss(0, 1))) / 2))
            n["start"] = max(0, round(n["start"] + time * timing_ms / 60000 * bpm * music.PPQ))
            n["velocity"] = min(1.0, max(0.02, n["velocity"] + level * velocity))
    return _rework(pattern, channel, start, end, rework)


@tool()
def copy_notes(pattern: Ref, to_start: float, start: float = 0, end: float | None = None, channel: Ref | None = None,
               to_pattern: Ref | None = None, to_channel: Ref | None = None, times: int = 1) -> dict:
    """Copy notes to another place, pattern or channel, repeated end to end times over (needs end when times > 1)."""
    limit(times, 1, 64, "times")
    if times > 1 and end is None:
        raise ValueError("Give end, so the length of one repeat is known")
    state = session()
    source = pattern_index(pattern, state)
    target = source if to_pattern is None else pattern_index(to_pattern, state)
    wanted = None if channel is None else channel_index(channel, state)
    other = None if to_channel is None else channel_index(to_channel, state)
    chosen = [n for n in lynx.read_notes(source)[0] if _inside(n, wanted, start, end)]
    if not chosen:
        raise ValueError("There are no notes in that range")
    made = []
    for turn in range(times):
        offset = music.ticks(to_start - start + turn * ((end or 0) - start if times > 1 else 0))
        made += [{**n, "start": n["start"] + offset, "channel": n["channel"] if other is None else other} for n in chosen]
    if min(n["start"] for n in made) < 0:
        raise ValueError("That would put notes before the pattern's start")
    return lynx.edit_notes(target, lambda existing: (existing + made, {"added": len(made), "notes_in_pattern": len(existing) + len(made)}))


def _rework(pattern: Ref, channel: Ref | None, start: float, end: float | None, rework: Callable[[list[dict]], None]) -> dict:
    state = session()
    index = pattern_index(pattern, state)
    wanted = None if channel is None else channel_index(channel, state)

    def change(notes: list[dict]):
        chosen = [n for n in notes if _inside(n, wanted, start, end)]
        if not chosen:
            raise ValueError("There are no notes in that range")
        rework(chosen)
        return notes, {"changed_notes": len(chosen)}
    return lynx.edit_notes(index, change)


# --- harmony ----------------------------------------------------------------------------------------------------

# Instruments that play no pitches, by the numbers the Remote API gives LYNX's own: Kick, Snare, Hat, Clap, controller,
# Drumpad, DrumSynth, Fruit Kick, BassDrum, Drumaxx, Fruity Slicer, Slicex and FPC. A sampler or plugin does not tell.
UNPITCHED = {"audioClip", *(f"native:{kind}" for kind in (0, 1, 2, 3, 8, 10, 12, 23, 24, 36, 50, 51, 52))}


def _pitched(state: dict, pattern: int, wanted: set[int] | None) -> list[dict]:
    """A pattern's sounding notes, from the wanted channels or from every channel that plays pitches."""
    if not state["patterns"][pattern]["noteCount"]:
        return []
    return [n for n in lynx.read_notes(pattern)[0] if not n["muted"] and
            (n["channel"] in wanted if wanted is not None else state["channels"][n["channel"]]["instrument"] not in UNPITCHED)]


def _keys(state: dict, wanted: set[int] | None) -> list[dict]:
    """The song's likeliest keys: a single pattern is often too short to tell, for example, C major from A minor."""
    found = [(n["key"], n["length"]) for i in range(len(state["patterns"])) for n in _pitched(state, i, wanted)]
    return harmony.detect(found)


def _place(tick: int, bar: int) -> dict:
    return {"beat": music.beats(tick), "bar": tick // bar + 1}


@tool(reads=True)
def analyze_harmony(pattern: Ref | None = None, channels: list[Ref] | None = None, key: str | None = None,
                    window: Literal["auto", "beat", "half", "bar"] = "auto") -> dict:
    """Key of the song and, for one pattern, its chords with Roman numerals. Name the channels when a sampler plays drums.

    window "auto" starts a chord where two or more notes start together, or goes bar by bar for arpeggios and melodies.
    key, e.g. "Bb minor", replaces the detected one. missing and extra say how a chord's notes differ from its name.
    """
    state = session()
    wanted = None if channels is None else {channel_index(c, state) for c in channels}
    likely = _keys(state, wanted)
    if not likely and key is None:
        raise ValueError("There are not enough pitched notes to analyse")
    root, minor, name = harmony.parse_key(key or likely[0]["key"])
    result = {"key": name, "key_given": key is not None, "likely_keys": likely}
    if pattern is None:
        return result
    index = pattern_index(pattern, state)
    notes = _pitched(state, index, wanted)
    if not notes:
        raise ValueError("That pattern has no pitched notes")
    flats = harmony.uses_flats(root, minor)
    chords = harmony.progression(notes, window, state["barTicks"])
    return {**result, "pattern": state["patterns"][index]["name"],
            "progression": " | ".join(harmony.symbol(c, flats) or "?" for c in chords),
            "numerals": " | ".join(harmony.numeral(c, root, minor) or "?" for c in chords),
            "chords": [{**_place(c["start"], state["barTicks"]), "length": music.beats(c["end"] - c["start"]),
                        "chord": harmony.symbol(c, flats), "numeral": harmony.numeral(c, root, minor),
                        "notes": [music.note_name(k, flats) for k in c["keys"]],
                        **{k: [harmony.spell(n, flats) for n in c[k]] for k in ("missing", "extra") if c[k]}}
                       for c in chords],
            "lowest": music.note_name(min(n["key"] for n in notes), flats), "highest": music.note_name(max(n["key"] for n in notes), flats)}


@tool(reads=True)
def check_bass(bass_pattern: Ref, bass_channel: Ref, chords_pattern: Ref | None = None, chords_channels: list[Ref] | None = None,
               key: str | None = None) -> dict:
    """Check each bass note against the chord above it: its role in the chord, and which notes clash.

    chords_pattern defaults to the bass's own pattern; the shorter of the two repeats under the other. A "passing" note is
    outside the chord but short; a "clash" is long and a semitone from a chord note; an "outside" note is long but milder.
    """
    state = session()
    bass_at, bass = pattern_index(bass_pattern, state), channel_index(bass_channel, state)
    chords_at = bass_at if chords_pattern is None else pattern_index(chords_pattern, state)
    wanted = None if chords_channels is None else {channel_index(c, state) for c in chords_channels}
    if wanted is not None and bass in wanted and chords_at == bass_at:
        raise ValueError("The bass channel cannot be one of the chord channels")
    low = _pitched(state, bass_at, {bass})
    high = [n for n in _pitched(state, chords_at, wanted) if n["channel"] != bass]
    if not low or not high:
        raise ValueError("The bass channel has no notes in that pattern" if not low else
                         "There are no chord notes besides the bass; give chords_pattern or chords_channels")
    likely = _keys(state, None if wanted is None else wanted | {bass})
    root, minor, name = harmony.parse_key(key or likely[0]["key"])
    flats = harmony.uses_flats(root, minor)
    sizes = [state["patterns"][i]["effectiveLengthTicks"] for i in (bass_at, chords_at)]
    span = max(sizes)
    low = harmony.repeat(low, sizes[0], span)
    chords = harmony.repeat_chords(harmony.progression(high, "auto", state["barTicks"]), sizes[1], span)
    counts: dict[str, int] = {}
    problems = []
    for note in sorted(low, key=lambda n: n["start"]):
        found = harmony.judge_bass(note, chords)
        counts[found["role"]] = counts.get(found["role"], 0) + 1
        if found["role"] in ("clash", "outside", "passing"):
            problems.append({**_place(note["start"], state["barTicks"]), "note": music.note_name(note["key"], flats),
                             "length": music.beats(note["length"]), "chord": harmony.symbol(found["chord"], flats),
                             "verdict": found["role"], "nearest_chord_note": music.note_name(found["nearest"], flats)})
    return {"key": name, "bass_notes": len(low), "roles": counts,
            "clashes": counts.get("clash", 0), "notes_to_check": problems[:100]}
