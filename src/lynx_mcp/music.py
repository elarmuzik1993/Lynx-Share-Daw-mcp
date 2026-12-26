"""Musical units and theory: fader laws, note names, scales, chords, key detection."""
from __future__ import annotations

import math
import re

PPQ = 960
MAX_FADER_DB = 5.58  # the top of LYNX's mixer fader


# --- levels -----------------------------------------------------------------------------------------------------
# LYNX's fader curve: gain = (11^v - 1) / 10, with v = 1.25 * position on the mixer and v = position on a channel.

def _gain(v: float) -> float:
    return (11.0 ** v - 1.0) / 10.0


def _position(gain: float) -> float:
    return math.log(10.0 * gain + 1.0) / math.log(11.0) if gain > 0 else 0.0


def to_db(gain: float) -> float | None:
    """Decibels, or None for silence (JSON has no -infinity)."""
    return round(20.0 * math.log10(gain), 2) if gain > 1e-6 else None


def from_db(db: float) -> float:
    return 0.0 if db <= -120 else 10.0 ** (db / 20.0)


def mixer_db(position: float) -> float | None:
    return to_db(_gain(1.25 * position))


def mixer_position(db: float) -> float:
    if db > MAX_FADER_DB + 0.05:
        raise ValueError(f"A mixer fader goes up to +{MAX_FADER_DB} dB; {db} dB is too high")
    return min(1.0, _position(from_db(db)) / 1.25)


def channel_db(position: float) -> float | None:
    return to_db(_gain(position))


def channel_position(db: float) -> float:
    if db > 0.01:
        raise ValueError(f"A channel's volume goes up to 0 dB; use its mixer track for more ({db} dB asked)")
    return min(1.0, _position(from_db(db)))


# --- time -------------------------------------------------------------------------------------------------------

def ticks(beats: float) -> int:
    """Beats are quarter notes, whatever the meter."""
    return round(beats * PPQ)


def beats(tick: float) -> float:
    return round(tick / PPQ, 4)


# --- notes ------------------------------------------------------------------------------------------------------

LETTERS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
SHARPS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
FLATS = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
# The usual name of each key: the spelling with fewer sharps or flats.
MAJOR_KEYS = ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
MINOR_KEYS = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "G#", "A", "Bb", "B"]


def pitch_class(name: str) -> int:
    match = re.fullmatch(r"([A-Ga-g])([#b]*)", name.strip())
    if not match:
        raise ValueError(f"'{name}' is not a note name such as C, F# or Bb")
    return (LETTERS[match[1].upper()] + match[2].count("#") - match[2].count("b")) % 12


def key_number(value: int | str) -> int:
    """A MIDI key from a number or a name; middle C is C4 = 60 (LYNX's own piano roll labels it C5)."""
    if isinstance(value, str) and not value.strip().lstrip("-").isdigit():
        match = re.fullmatch(r"([A-Ga-g])([#b]*)(-?\d+)", value.strip())
        if not match:
            raise ValueError(f"'{value}' is not a note such as C4, F#3 or Bb2")
        number = LETTERS[match[1].upper()] + match[2].count("#") - match[2].count("b") + 12 * (int(match[3]) + 1)
    else:
        number = int(value)
    if not 0 <= number <= 127:
        raise ValueError(f"Note {value} is outside 0-127")
    return number


def note_name(key: int, flats: bool = False) -> str:
    return f"{(FLATS if flats else SHARPS)[key % 12]}{key // 12 - 1}"


SCALES = {
    "major": (0, 2, 4, 5, 7, 9, 11), "minor": (0, 2, 3, 5, 7, 8, 10), "harmonic minor": (0, 2, 3, 5, 7, 8, 11),
    "melodic minor": (0, 2, 3, 5, 7, 9, 11), "dorian": (0, 2, 3, 5, 7, 9, 10), "phrygian": (0, 1, 3, 5, 7, 8, 10),
    "lydian": (0, 2, 4, 6, 7, 9, 11), "mixolydian": (0, 2, 4, 5, 7, 9, 10), "locrian": (0, 1, 3, 5, 6, 8, 10),
    "major pentatonic": (0, 2, 4, 7, 9), "minor pentatonic": (0, 3, 5, 7, 10), "blues": (0, 3, 5, 6, 7, 10),
    "phrygian dominant": (0, 1, 4, 5, 7, 8, 10), "whole tone": (0, 2, 4, 6, 8, 10), "chromatic": tuple(range(12)),
}


def scale_classes(root: str, scale: str) -> set[int]:
    if scale.lower() not in SCALES:
        raise ValueError(f"Unknown scale '{scale}'. Known: {', '.join(SCALES)}")
    base = pitch_class(root)
    return {(base + step) % 12 for step in SCALES[scale.lower()]}


def nearest_in_scale(key: int, classes: set[int]) -> int:
    for distance in range(12):
        for candidate in (key - distance, key + distance):
            if candidate % 12 in classes and 0 <= candidate <= 127:
                return candidate
    return key


CHORDS = {
    "": (0, 4, 7), "maj": (0, 4, 7), "m": (0, 3, 7), "min": (0, 3, 7), "-": (0, 3, 7), "5": (0, 7), "6": (0, 4, 7, 9),
    "m6": (0, 3, 7, 9), "69": (0, 4, 7, 9, 14), "7": (0, 4, 7, 10), "maj7": (0, 4, 7, 11), "M7": (0, 4, 7, 11),
    "m7": (0, 3, 7, 10), "min7": (0, 3, 7, 10), "-7": (0, 3, 7, 10), "mmaj7": (0, 3, 7, 11), "mM7": (0, 3, 7, 11),
    "dim": (0, 3, 6), "dim7": (0, 3, 6, 9), "m7b5": (0, 3, 6, 10), "aug": (0, 4, 8), "+": (0, 4, 8), "aug7": (0, 4, 8, 10),
    "sus2": (0, 2, 7), "sus4": (0, 5, 7), "sus": (0, 5, 7), "7sus4": (0, 5, 7, 10), "add9": (0, 4, 7, 14),
    "madd9": (0, 3, 7, 14), "9": (0, 4, 7, 10, 14), "maj9": (0, 4, 7, 11, 14), "m9": (0, 3, 7, 10, 14),
    "7b9": (0, 4, 7, 10, 13), "7#9": (0, 4, 7, 10, 15), "11": (0, 4, 7, 10, 14, 17), "m11": (0, 3, 7, 10, 14, 17),
    "13": (0, 4, 7, 10, 14, 21), "maj13": (0, 4, 7, 11, 14, 21), "m13": (0, 3, 7, 10, 14, 21),
}


def parse_chord(symbol: str) -> tuple[int, tuple[int, ...], int | None]:
    """(root class, intervals, slash-bass class or None)."""
    match = re.fullmatch(r"([A-G][#b]?)([^/]*)(?:/([A-G][#b]?))?", symbol.strip())
    if not match or match[2].strip("()") not in CHORDS:
        raise ValueError(f"Chord '{symbol}' is not understood. Examples: C, Am, F#m7, Bbmaj9, Gsus4, D/F#")
    return pitch_class(match[1]), CHORDS[match[2].strip("()")], pitch_class(match[3]) if match[3] else None


def voice_chords(symbols: list[str], octave: int = 4) -> list[list[int]]:
    """Keys for each chord, each voiced close to the one before it so the parts move smoothly."""
    result: list[list[int]] = []
    centre = 12 * (octave + 1) + 5
    for symbol in symbols:
        root, intervals, bass = parse_chord(symbol)
        classes = [(root + i) % 12 for i in intervals]
        start = 12 * (octave + 1) + root
        close = [start + i for i in intervals]
        options = []
        for inversion in range(len(close)):
            keys = sorted(close[inversion:] + [k + 12 for k in close[:inversion]])
            for shift in (-24, -12, 0, 12):
                options.append([k + shift for k in keys])
        previous = result[-1] if result else None
        if previous is None:
            keys = min(options, key=lambda ks: abs(sum(ks) / len(ks) - centre))
        else:
            def movement(ks: list[int]) -> float:
                moved = sum(min(abs(k - p) for p in previous) for k in ks) / len(ks)
                return moved + 0.15 * abs(sum(ks) / len(ks) - centre)
            keys = min(options, key=movement)
        assert {k % 12 for k in keys} == set(classes)
        if bass is not None:
            keys = [min(keys) - (min(keys) - bass) % 12 - (12 if (min(keys) - bass) % 12 == 0 else 0)] + keys
        result.append([k for k in keys if 0 <= k <= 127])
    return result


_MAJOR = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
_MINOR = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)


def detect_key(notes: list[tuple[int, float]]) -> list[dict]:
    """The likeliest keys of (key, duration) pairs, by correlation with the Krumhansl-Kessler profiles."""
    weights = [0.0] * 12
    for key, duration in notes:
        weights[key % 12] += duration
    if len([w for w in weights if w]) < 2:
        return []

    def correlation(profile: tuple[float, ...], root: int) -> float:
        rotated = [profile[(i - root) % 12] for i in range(12)]
        ma, mb = sum(weights) / 12, sum(rotated) / 12
        top = sum((a - ma) * (b - mb) for a, b in zip(weights, rotated))
        size = math.sqrt(sum((a - ma) ** 2 for a in weights) * sum((b - mb) ** 2 for b in rotated))
        return top / size if size else 0.0

    found = [{"key": f"{names[r]} {mode}", "score": round(correlation(profile, r), 3)}
             for r in range(12) for mode, profile, names in (("major", _MAJOR, MAJOR_KEYS), ("minor", _MINOR, MINOR_KEYS))]
    return sorted(found, key=lambda item: -item["score"])[:3]
