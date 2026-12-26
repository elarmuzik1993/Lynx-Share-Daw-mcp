"""Chord naming, Roman numerals, bass roles and control snapping. Needs no LYNX."""
import pytest

from lynx_mcp import harmony, mix_tools, music

BAR = 4 * music.PPQ


def note(key, start, length, channel=0):
    return {"key": music.key_number(key), "start": music.ticks(start), "length": music.ticks(length), "channel": channel}


def named(text, flats=False):
    keys = [music.key_number(k) for k in text.split()]
    return harmony.symbol(harmony.name_chord({k % 12 for k in keys}, min(keys) % 12), flats)


@pytest.mark.parametrize("notes, expected", [
    ("C4 E4 G4", "C"), ("A3 C4 E4", "Am"), ("E3 C4 G4", "C/E"), ("A3 C4 E4 G4", "Am7"), ("C4 E4 G4 A4", "C6"),
    ("G3 A3 C4 E4", "Am7/G"), ("G3 B3 D4 F4", "G7"), ("F3 A3 C4 E4", "Fmaj7"), ("B3 D4 F4", "Bdim"), ("B3 D4 F4 A4", "Bm7b5"),
    ("D3 F3 A3 B3", "Dm6"), ("C4 F4 G4", "Csus4"), ("F3 C4 G4", "Fsus2"), ("G3 C4 D4 F4", "G7sus4"), ("C3 G3", "C5"),
    ("C3 E3 Bb3", "C7"), ("G3 B3 F4 A4", "G9"), ("C4 E4 G#4", "Caug"), ("B3 D4 F4 G#4", "Bdim7"), ("C4 E4 G4 D5", "Cadd9"),
    ("E3 G#3 D4 G4", "E7#9"), ("A3 C4", "Am"), ("C4 D4", None), ("C4 C#4 D4 D#4", None), ("C4", None),
])
def test_chord_names(notes, expected):
    assert named(notes) == expected


@pytest.mark.parametrize("quality", [q for q in harmony.QUALITIES])
def test_every_chord_is_named_in_every_key(quality):
    """In root position each chord gets its own name back, whatever the root."""
    for root in range(12):
        found = harmony.name_chord({(root + i) % 12 for i in music.CHORDS[quality]}, root)
        assert (found["root"], harmony.SHAPES[found["quality"]]) == (root, harmony.SHAPES[quality])


def test_written_chords_are_read_back():
    symbols = ["Am7", "Fmaj7", "C", "G/B", "Bbm9", "F#dim", "D7", "Esus4"]
    for symbol, keys in zip(symbols, music.voice_chords(symbols)):
        found = harmony.name_chord({k % 12 for k in keys}, music.parse_chord(symbol)[0])
        assert harmony.symbol(found, "b" in symbol[1:2]) == symbol.split("/")[0]


@pytest.mark.parametrize("key, chords, expected", [
    ("C major", ["Dm7", "G7", "Cmaj7", "Am", "Bdim", "Bb"], ["ii7", "V7", "Imaj7", "vi", "vii°", "bVII"]),
    ("A minor", ["Am", "F", "C", "G", "E7", "Bm7b5", "G#dim7"], ["i", "VI", "III", "VII", "V7", "iiø7", "#vii°7"]),
])
def test_numerals(key, chords, expected):
    tonic, minor, _ = harmony.parse_key(key)
    found = [harmony.name_chord({(r + i) % 12 for i in shape}, r) for r, shape, _ in map(music.parse_chord, chords)]
    assert [harmony.numeral(c, tonic, minor) for c in found] == expected


def test_keys_and_spelling():
    assert harmony.parse_key("bbm") == (10, True, "Bb minor") and harmony.parse_key("A# minor")[2] == "Bb minor"
    assert harmony.uses_flats(*harmony.parse_key("F major")[:2]) and not harmony.uses_flats(*harmony.parse_key("E minor")[:2])
    assert named("Bb3 D4 F4", flats=True) == "Bb"
    with pytest.raises(ValueError):
        harmony.parse_key("H major")


def names(notes, window="auto"):
    return [(harmony.symbol(c, False), music.beats(c["start"]), music.beats(c["end"])) for c in harmony.progression(notes, window, BAR)]


def test_block_chords_with_strum_melody_and_stabs():
    held = [note(k, s + i * 0.03, 4) for s, ks in ((0, "A3 C4 E4"), (4, "F3 A3 C4")) for i, k in enumerate(ks.split())]
    assert [n[0] for n in names(held)] == ["Am", "F"]
    melody = [note("B5", 1, 0.5), note("D5", 5, 0.5)]
    assert [n[0] for n in names(held + melody)] == ["Am", "F"]
    stabs = [note(k, s, 0.25) for s in (0, 1, 2, 3) for k in ("C4", "E4", "G4")] + [note(k, 4, 0.25) for k in ("G3", "B3", "D4")]
    assert [n[:2] for n in names(stabs)] == [("C", 0), ("G", 4)]


def test_arpeggio_goes_by_bar():
    arpeggio = [note(k, bar * 4 + i * 0.5, 0.5) for bar, ks in enumerate(("A3 C4 E4 C4", "F3 A3 C4 A3"))
                for i, k in enumerate(ks.split() * 2)]
    assert names(arpeggio) == [("Am", 0, 4), ("F", 4, 8)]


def test_bass_roles():
    chords = harmony.progression([note(k, 0, 4) for k in ("C4", "E4", "G4")] + [note(k, 4, 4) for k in ("A3", "C4", "E4")], "auto", BAR)

    def role(key, start, length):
        return harmony.judge_bass(note(key, start, length), chords)["role"]
    assert [role("C2", 0, 1), role("E2", 1, 1), role("G2", 2, 1), role("A1", 4, 2)] == ["root", "3rd", "5th", "root"]
    assert role("F2", 0, 2) == "clash" and role("F2", 0, 0.5) == "passing" and role("A1", 0, 2) == "outside"
    assert music.note_name(harmony.judge_bass(note("F2", 0, 2), chords)["nearest"]) == "E2"
    seventh = harmony.progression([note(k, 0, 4) for k in ("C4", "E4", "G4", "A4")], "auto", BAR)
    under = [harmony.judge_bass(note(k, 0, 4), seventh) for k in ("A1", "C2")]
    assert [(harmony.symbol(u["chord"], False), u["role"]) for u in under] == [("Am7", "root"), ("C6", "root")]
    assert len(harmony.repeat([note("C2", 0, 1), note("G2", 6, 1)], 2 * BAR, 4 * BAR)) == 4
    assert [c["start"] // BAR for c in harmony.repeat_chords(chords, 2 * BAR, 4 * BAR)] == [0, 1, 2, 3]


def test_snapping():
    def snap(steps, value):
        return mix_tools._snap({"numSteps": steps}, value)
    assert [snap(2, v) for v in (0.0, 0.3, 0.5, 0.6, 1.0)] == [0, 0, 1, 1, 1]
    assert snap(5, 0.3) == 0.25 and snap(4, 0.3) == pytest.approx(1 / 3)
    for free in (None, 0, 1, 2**31 - 1):
        assert snap(free, 0.3) == 0.3
    assert mix_tools._snap({}, 0.3) == 0.3  # LYNX's own effects do not report steps
