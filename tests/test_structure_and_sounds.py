"""Renumbering after a deletion, the mix check, samples and the preview player. Needs no LYNX."""
import copy
import sys
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from lynx_mcp import audio, audio_tools, sound_tools
from lynx_mcp.client import LynxError
from lynx_mcp.structure_tools import remove_channel, remove_pattern


def clip(kind, index, start=0):
    return [index if kind == 0 else 0, 0, start, 960, 0, kind, index if kind else -1]


def project():
    """Four channels (A-D) and three patterns, with something of every kind that refers to them."""
    return {
        "bpm": 120, "currentPattern": 2, "mixer": [{"name": "Master"}, {"name": "Insert 1"}, {"name": "Insert 2"}, {"name": "Insert 3"}],
        "channels": [{"name": "A", "mixer": 1}, {"name": "B"}, {"name": "C", "layer": {"children": [0, 1, 3]}},
                     {"name": "D", "loopStarter": [2, "", "", False]}],
        "patterns": [{"name": "P0", "notes": [[0, 1, 0, 60, 0.8], [0, 1, 1, 61, 0.8], [0, 1, 3, 63, 0.8]], "channelLoops": [[1, 4], [2, 8]]},
                     {"name": "P1", "notes": [[0, 1, 1, 61, 0.8]],
                      "events": [{"target": ["channelPan", 3, -1, -1], "events": [[0, 1]]}, {"target": ["mixerPan", 3, -1, -1], "events": [[0, 1]]}]},
                     {"name": "P2", "notes": []}],
        "automations": [{"name": "vol B", "target": ["channelVolume", 1, -1, -1], "points": [], "rackSlot": 2},
                        {"name": "vol D", "target": ["channelVolume", 3, -1, -1], "points": [], "rackSlot": 3},
                        {"name": "mix 3", "target": ["mixerVolume", 3, -1, -1], "points": []}],
        "playlist": [clip(0, 0), clip(0, 1), clip(0, 2), clip(1, 1), clip(1, 3), clip(2, 0), clip(2, 1), clip(2, 2)],
        "arrangements": [{"name": "Main"}, {"name": "Alt", "clips": [clip(0, 2), clip(1, 1), clip(1, 2), clip(2, 1)]}],
    }


def test_remove_channel_renumbers_everything():
    d = project()
    result = remove_channel(d, 1)
    assert result == {"deleted": "B", "notes_removed": 2, "clips_removed": 3, "automations_removed": 1, "channels_left": 3}
    assert [c["name"] for c in d["channels"]] == ["A", "C", "D"] and d["channels"][1]["layer"]["children"] == [0, 2]
    assert [n[2:4] for n in d["patterns"][0]["notes"]] == [[0, 60], [2, 63]] and d["patterns"][0]["channelLoops"] == [[1, 8]]
    assert [e["target"][:2] for e in d["patterns"][1]["events"]] == [["channelPan", 2], ["mixerPan", 3]]
    assert [(a["name"], a["target"][1], a.get("rackSlot")) for a in d["automations"]] == [("vol D", 2, 1), ("mix 3", 3, None)]
    assert d["playlist"] == [clip(0, 0), clip(0, 1), clip(0, 2), clip(1, 2), clip(2, 0), clip(2, 1)]
    assert d["arrangements"][1]["clips"] == [clip(0, 2), clip(1, 1), clip(2, 0)]


def test_remove_pattern_renumbers_everything():
    d = project()
    assert remove_pattern(d, 1) == {"deleted": "P1", "clips_removed": 1, "patterns_left": 2}
    assert [c for c in d["playlist"] if c[5] == 0] == [clip(0, 0), clip(0, 1)] and len(d["playlist"]) == 7
    assert d["arrangements"][1]["clips"][0] == clip(0, 1) and d["currentPattern"] == 1
    assert d["channels"][3]["loopStarter"][0] == 1
    remove_pattern(d, 1)
    assert "loopStarter" not in d["channels"][3] and d["currentPattern"] == 0
    with pytest.raises(ValueError, match="at least one"):
        remove_pattern(d, 0)


@pytest.mark.parametrize("place, field", [((), "midiLinks"), ((), "somethingNew"), (("patterns", 0), "heldNotes"), (("automations", 0), "links"),
                                          (("arrangements", 1), "blocks")])
def test_what_is_not_understood_is_refused(place, field):
    d = project()
    at = d
    for part in place:
        at = at[part]
    at[field] = [1]
    before = copy.deepcopy(d)
    with pytest.raises(LynxError, match=field):
        remove_channel(d, 1)
    assert d == before


def test_pattern_removal_allows_controller_links():
    d = {**project(), "midiLinks": [[1, 0, "channelVolume", 1, -1, -1]]}
    remove_pattern(d, 0)
    assert d["midiLinks"] == [[1, 0, "channelVolume", 1, -1, -1]]


# --- mix check ---

def track(name, rms=-20.0, peak=-6.0, correlation=1.0, silent=False, **bands):
    if silent:
        return {"name": name, "silent": True}
    levels = {b: -60.0 for b, _, _ in audio.BANDS} | bands
    return {"name": name, "silent": False, "rms_db": rms, "true_peak_dbtp": peak, "correlation": correlation, "integrated_lufs": rms, "bands_db": levels}


def master(**changes):
    return {"true_peak_dbtp": -3.0, "full_scale_samples": 0, "crest_factor_db": 14.0, "rms_db": -18.0,
            "stereo": {"correlation": 0.8, "left_minus_right_db": 0.2}, **changes}


def test_mix_check_stays_quiet_on_a_good_mix():
    assert audio_tools.find_problems(master(), [track("Kick", sub=-2), track("Bass", bass=-2), track("Lead", mids=-1)]) == []


def test_mix_check_finds_problems():
    found = audio_tools.find_problems(master(true_peak_dbtp=0.4, full_scale_samples=12, crest_factor_db=5, stereo={"correlation": -0.2, "left_minus_right_db": -3}),
                                      [track("Kick", bass=-2), track("Bass", rms=-21, bass=-3), track("Wide", correlation=-0.5, mids=-1), track("Mute", silent=True)])
    about = [(f["severity"], f["about"]) for f in found]
    assert about == [("high", "Master"), ("high", "Master"), ("high", "Wide"), ("medium", "Master"), ("medium", "Master"), ("medium", "Kick + Bass"), ("low", "Mute")]


# --- samples ---

def tone(path, seconds=0.5, rate=44100):
    with wave.open(str(path), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes((8000 * np.sin(np.arange(int(seconds * rate)) / 20)).astype("<i2").tobytes())
    return path


def test_find_sounds(tmp_path, monkeypatch):
    (tmp_path / "Drums/808").mkdir(parents=True)
    for name in ("Drums/808/Kick Long.wav", "Drums/Kick 808.wav", "Drums/Snare.wav", "Drums/notes.txt", "Drums/.Kick 808.wav"):
        (tmp_path / name).touch()

    def names(query):
        return [Path(s).name for s in sound_tools.find_sounds(query, str(tmp_path))["sounds"]]
    assert names("808 kick") == ["Kick 808.wav", "Kick Long.wav"] and names("snare|long") == ["Snare.wav", "Kick Long.wav"]
    assert names("tuba") == []
    monkeypatch.setenv("LYNX_MCP_ALLOWED_PATHS", str(tmp_path / "Drums/808"))
    with pytest.raises(ValueError):
        sound_tools.find_sounds("kick", str(tmp_path))


def test_place_samples(tmp_path):
    d = project()
    made = sound_tools.place_samples(d, [{"path": str(tone(tmp_path / "Hit.wav"))}, {"path": str(tone(tmp_path / "Loop.wav", 2)), "at": 8}])
    assert [(m["index"], m["mixer_track"]) for m in made] == [(4, 2), (5, 3)]  # Insert 1 is taken
    assert d["channels"][4]["instrument"] == "sampler" and d["channels"][5]["instrument"] == "audioClip"
    assert made[1]["length_beats"] == 4 and d["playlist"][-1] == [0, 1, 8 * 960, 4 * 960, 0, 1, 5]
    with pytest.raises(ValueError):
        sound_tools.place_samples(d, [{"path": str(tmp_path / "missing.wav")}])


def test_float_wav_length(tmp_path):
    import struct
    body = b"\0" * 44100 * 4
    head = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(body), b"WAVE", b"fmt ", 16, 3, 1, 44100, 176400, 4, 32, b"data", len(body))
    (tmp_path / "f.wav").write_bytes(head + body)
    assert sound_tools._seconds(tmp_path / "f.wav") == pytest.approx(1)


# --- preview player ---

def test_preview_files_round_trip(tmp_path):
    sound = 0.5 * np.sin(np.arange(4800) / 7)[:, None] * [1, 0.5]
    audio.write_wav(tmp_path / "x.wav", sound, 48000)
    back, rate = audio.read_wav(tmp_path / "x.wav")
    assert rate == 48000 and np.max(np.abs(back - sound)) < 1e-4


def test_player_is_stopped_and_its_file_removed(tmp_path, monkeypatch):
    import subprocess
    file = tmp_path / "p.wav"
    file.touch()
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    monkeypatch.setattr(audio_tools, "_player", {"process": process, "file": str(file)})
    began = time.monotonic()
    assert audio_tools._hush() is True and not file.exists() and process.poll() is not None and time.monotonic() - began < 5
    assert audio_tools._hush() is False
    monkeypatch.setenv("LYNX_MCP_PLAYER", "my-player --quiet")
    assert audio_tools._player_command() == ["my-player", "--quiet"]
