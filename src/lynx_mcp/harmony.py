"""Naming what is played: chords, Roman numerals, and how a bass line fits the chords above it.

Notes are LYNX's own (start, length, key, in ticks). A chord is a dict with start, end, keys, root, quality, bass, missing
and extra; root is None when the notes make no chord that has a name.
"""
from __future__ import annotations

import re

from . import music

# Commonest first: where two names fit equally well (Am7 and C6, Csus4 and Fsus2), the earlier one wins unless the bass decides.
QUALITIES = ["", "m", "7", "m7", "maj7", "dim", "m7b5", "dim7", "sus4", "sus2", "aug", "6", "m6", "mmaj7", "7sus4", "add9", "madd9",
             "9", "m9", "maj9", "7b9", "7#9", "69", "aug7", "11", "m11", "13", "m13", "maj13", "5"]
SHAPES = {q: {i % 12 for i in music.CHORDS[q]} for q in QUALITIES}
NUMERALS = ["I", "bII", "II", "bIII", "III", "IV", "#IV", "V", "bVI", "VI", "bVII", "VII"]
MINOR_NUMERALS = ["I", "bII", "II", "III", "#III", "IV", "#IV", "V", "VI", "#VI", "VII", "#VII"]
SUFFIXES = {"dim": "°", "dim7": "°7", "m7b5": "ø7", "aug": "+", "aug7": "+7"}
ROLES = {0: "root", 1: "b9", 2: "9th", 3: "3rd", 4: "3rd", 5: "4th", 6: "b5", 7: "5th", 8: "#5", 9: "6th", 10: "7th", 11: "7th"}


def spell(pitch: int, flats: bool) -> str:
    return (music.FLATS if flats else music.SHARPS)[pitch % 12]


def detect(notes: list[tuple[int, float]]) -> list[dict]:
    return music.detect_key(notes)


def parse_key(text: str) -> tuple[int, bool, str]:
    """(tonic, minor?, conventional name) from "Bb minor", "F# major", "Am" or "C"."""
    match = re.fullmatch(r"([A-Ga-g][#b]?)\s*(major|maj|minor|min|m)?", text.strip())
    if not match:
        raise ValueError(f"Key '{text}' is not understood; write it like 'Bb minor' or 'C major'")
    root, minor = music.pitch_class(match[1]), (match[2] or "major") in ("minor", "min", "m")
    return root, minor, f"{(music.MINOR_KEYS if minor else music.MAJOR_KEYS)[root]} {'minor' if minor else 'major'}"


def uses_flats(root: int, minor: bool) -> bool:
    return (root + 3 if minor else root) % 12 in {5, 10, 3, 8, 1}  # F, Bb, Eb, Ab, Db major and their relative minors


# --- naming a chord ---------------------------------------------------------------------------------------------

def name_chord(classes: set[int], bass: int) -> dict:
    """The best name for a set of pitch classes over a bass note."""
    nameless = {"root": None, "quality": None, "bass": bass, "missing": [], "extra": []}
    if len(classes) == 2:
        a, b = classes
        if (a - b) % 12 not in (3, 4, 5, 7, 8, 9):  # only a third or a fifth, either way up, suggests a chord
            return nameless
    if len(classes) < 2:
        return nameless
    best, choice = 0.0, None
    for order, quality in enumerate(QUALITIES):
        shape = SHAPES[quality]
        for root in classes:  # a chord without its root is not guessed at
            wanted = {(root + i) % 12 for i in shape}
            missing, extra = wanted - classes, classes - wanted
            fifth = {(root + 7) % 12} if len(shape) > 2 else set()
            score = len(wanted & classes) - 0.4 * len(missing & fifth) - 1.1 * len(missing - fifth) - 1.2 * len(extra)
            score += 0.5 * (root == bass) - 0.01 * order
            if score > best + 1e-9:
                best, choice = score, (root, quality, missing, extra)
    if choice is None or len(choice[3]) > 1 or best < 0.5 * len(classes):
        return nameless
    root, quality, missing, extra = choice
    return {"root": root, "quality": quality, "bass": bass, "missing": sorted(missing), "extra": sorted(extra)}


def symbol(chord: dict, flats: bool) -> str | None:
    if chord["root"] is None:
        return None
    slash = f"/{spell(chord['bass'], flats)}" if chord["bass"] != chord["root"] else ""
    return f"{spell(chord['root'], flats)}{chord['quality']}{slash}"


def numeral(chord: dict, tonic: int, minor: bool = False) -> str | None:
    """The chord's place in the key: capitals for major chords, small letters for minor ones."""
    if chord["root"] is None:
        return None
    quality = chord["quality"]
    degree = (MINOR_NUMERALS if minor else NUMERALS)[(chord["root"] - tonic) % 12]
    if 3 in SHAPES[quality] and 4 not in SHAPES[quality]:
        accidental = degree[0] if degree[0] in "b#" else ""
        degree = accidental + degree[len(accidental):].lower()
        return degree + SUFFIXES.get(quality, quality.removeprefix("m"))
    return degree + SUFFIXES.get(quality, quality)


# --- finding the chords in a part -------------------------------------------------------------------------------

def progression(notes: list[dict], window: str, bar: int) -> list[dict]:
    """The chords of a part, one after another; a chord that carries on is listed once."""
    notes = sorted(notes, key=lambda n: (n["start"], n["key"]))
    end = max(n["start"] + n["length"] for n in notes)
    starts = _attacks(notes) if window == "auto" else []
    if starts:
        floor = 0.3
    else:
        size = {"beat": music.PPQ, "half": bar // 2}.get(window, bar)
        starts, floor = list(range(0, end, size)), 0.2
    found: list[dict] = []
    for start, stop in zip(starts, [*starts[1:], end]):
        chord = _sounding(notes, start, stop, floor)
        if chord is None:
            continue
        last = found[-1] if found else None
        if last and last["end"] == start and all(last[k] == chord[k] for k in ("root", "quality", "bass")) \
                and (chord["root"] is not None or last["keys"] == chord["keys"]):
            last["end"] = stop
        else:
            found.append(chord)
    return found


def _attacks(notes: list[dict]) -> list[int]:
    """Where chords are struck: two or more pitches starting together, give or take a strum. Empty for a part that is not chordal."""
    clusters: list[list[dict]] = []
    for note in notes:
        if clusters and note["start"] - clusters[-1][0]["start"] <= music.PPQ // 8:
            clusters[-1].append(note)
        else:
            clusters.append([note])
    struck = [c for c in clusters if len({n["key"] % 12 for n in c}) >= 2]
    full = [c for c in struck if len({n["key"] % 12 for n in c}) >= 3]
    # Mostly single notes means an arpeggio or a melody, which only makes chords over a longer stretch.
    return [c[0]["start"] for c in struck] if full and sum(map(len, struck)) >= len(notes) / 2 else []


def _sounding(notes: list[dict], start: int, stop: int, floor: float) -> dict | None:
    """The chord over a stretch, from the pitches that sound long enough to belong to it."""
    time: dict[int, int] = {}
    for n in notes:
        overlap = min(stop, n["start"] + n["length"]) - max(start, n["start"])
        if overlap > 0:
            time[n["key"]] = time.get(n["key"], 0) + overlap
    if not time:
        return None
    weight: dict[int, int] = {}
    for key, ticks in time.items():
        weight[key % 12] = weight.get(key % 12, 0) + ticks
    heard = {c for c, w in weight.items() if w >= floor * max(weight.values())}
    keys = sorted(k for k in time if k % 12 in heard)
    return {"start": start, "end": stop, "keys": keys, **name_chord(heard, keys[0] % 12)}


# --- bass -------------------------------------------------------------------------------------------------------

def repeat(notes: list[dict], size: int, span: int) -> list[dict]:
    """A pattern's notes looped to fill a longer one."""
    return [{**n, "start": n["start"] + turn} for turn in range(0, span, size) for n in notes if n["start"] + turn < span]


def repeat_chords(chords: list[dict], size: int, span: int) -> list[dict]:
    return [{**c, "start": c["start"] + turn, "end": c["end"] + turn} for turn in range(0, span, size) for c in chords
            if c["start"] + turn < span]


def judge_bass(note: dict, chords: list[dict]) -> dict:
    """What a bass note does under the chord it shares the most time with.

    The bass settles what the chord is: C E G A is C6 over a C, but Am7 over an A.
    """
    def shared(chord: dict) -> int:
        return min(chord["end"], note["start"] + note["length"]) - max(chord["start"], note["start"])
    chord = max(chords, key=shared)
    key = note["key"]
    if shared(chord) <= 0:
        return {"role": "no chord", "chord": chord, "nearest": key}
    tones = {k % 12 for k in chord["keys"]}
    if chord["root"] is not None:
        tones |= {(chord["root"] + i) % 12 for i in SHAPES[chord["quality"]]}  # a fifth the chord leaves out still fits
    nearest = music.nearest_in_scale(key, tones)
    chord = {**chord, "bass": chord["root"]}  # how the chord itself is voiced does not matter here
    if key % 12 in tones:
        renamed = name_chord({k % 12 for k in chord["keys"]} | {key % 12}, key % 12)
        if renamed["root"] is not None and not renamed["extra"]:
            chord |= renamed
        role = "chord note" if chord["root"] is None else ROLES[(key - chord["root"]) % 12]
    elif note["length"] <= music.PPQ // 2:
        role = "passing"
    else:
        role = "clash" if any((key - t) % 12 in (1, 11) for t in tones) else "outside"
    return {"role": role, "chord": chord, "nearest": nearest}
