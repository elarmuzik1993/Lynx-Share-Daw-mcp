"""Checks that need no LYNX: measurement against published reference values, theory, patches and path limits."""
import copy
import struct

import numpy as np
import pytest

from lynx_mcp import audio, client, flstudio, music, render

RATE = 48000


def sine(hz, level_db, seconds, rate=RATE, channels=2):
    wave = 10 ** (level_db / 20) * np.sin(2 * np.pi * hz * np.arange(int(seconds * rate)) / rate)
    return np.repeat(wave[:, None], channels, axis=1)


# --- EBU Tech 3341 / 3342 minimum requirements (tolerance 0.1 LU, and 1 LU for the range) ---

@pytest.mark.parametrize("rate", [44100, 48000, 96000])
@pytest.mark.parametrize("level", [-23.0, -33.0])
def test_ebu_3341_steady_tone(rate, level):
    found = audio.loudness(sine(1000, level, 20, rate), rate)
    for key in ("integrated_lufs", "momentary_max_lufs", "short_term_max_lufs"):
        assert found[key] == pytest.approx(level, abs=0.1)


def test_ebu_3341_relative_gate():
    parts = [(-36, 10), (-23, 60), (-36, 10)]
    sound = np.concatenate([sine(1000, level, s) for level, s in parts])
    assert audio.loudness(sound, RATE)["integrated_lufs"] == pytest.approx(-23, abs=0.1)


def test_ebu_3341_absolute_gate():
    sound = np.concatenate([sine(1000, level, s) for level, s in [(-72, 10), (-36, 10), (-23, 60), (-36, 10), (-72, 10)]])
    assert audio.loudness(sound, RATE)["integrated_lufs"] == pytest.approx(-23, abs=0.1)


@pytest.mark.parametrize("levels, expected", [((-20, -30), 10), ((-20, -15), 5), ((-40, -20), 20)])
def test_ebu_3342_range(levels, expected):
    sound = np.concatenate([sine(1000, level, 20) for level in levels])
    assert audio.loudness(sound, RATE)["loudness_range_lu"] == pytest.approx(expected, abs=1)


def test_true_peak_between_samples():
    # A quarter-rate sine sampled 45 degrees off its crests: every sample reads 3 dB below the real peak.
    wave = 0.5 * np.sin(np.pi / 2 * np.arange(RATE) + np.pi / 4)
    fade = np.minimum(1, np.minimum(np.arange(RATE), np.arange(RATE)[::-1]) / 4000)
    sound = (wave * fade)[:, None]
    assert audio.db(np.max(np.abs(sound))) == pytest.approx(-9.03, abs=0.05)
    assert audio.db(audio.true_peak(sound)) == pytest.approx(-6.02, abs=0.2)


def test_spectrum_and_stereo():
    assert max((s := audio.spectrum(sine(1000, -12, 2), RATE))["bands_db"], key=s["bands_db"].get) == "mids"
    assert s["strongest_hz"][0]["hz"] == pytest.approx(1000, abs=6)
    tone = sine(440, -12, 2)
    assert audio.measure(tone, RATE)["stereo"]["correlation"] == 1
    assert audio.measure(tone * [1, -1], RATE)["stereo"]["correlation"] == -1


def test_silences():
    sound = np.concatenate([sine(440, -12, 1), np.zeros((RATE, 2)), sine(440, -12, 1)])
    assert [(s["start"], s["end"]) for s in audio.silences(sound, RATE)] == [(1.0, 2.0)]


@pytest.mark.parametrize("bits", [16, 24, 32])
def test_read_wav(tmp_path, bits):
    values = [0.5, -0.5, 0.25, -1.0]
    body = b"".join(int(v * 2 ** (bits - 1)).to_bytes(bits // 8, "little", signed=True) for v in values)
    header = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(body), b"WAVE", b"fmt ", 16, 1, 2, RATE,
                         RATE * 2 * bits // 8, 2 * bits // 8, bits, b"data", len(body))
    (tmp_path / "x.wav").write_bytes(header + body)
    sound, rate = audio.read_wav(tmp_path / "x.wav")
    assert rate == RATE and sound.tolist() == [[0.5, -0.5], [0.25, -1.0]]


# --- music ---

def test_fader_law_matches_lynx():
    assert music.mixer_db(0.8) == pytest.approx(0, abs=0.01)
    assert music.mixer_db(1.0) == pytest.approx(5.59, abs=0.02)
    assert music.channel_db(1.0) == pytest.approx(0, abs=0.01)
    for level in (-60, -18, -6, 0, 3):
        assert music.mixer_db(music.mixer_position(level)) == pytest.approx(level, abs=0.02)
    with pytest.raises(ValueError):
        music.mixer_position(9)


def test_names_and_scales():
    assert [music.key_number(k) for k in ("C4", "Bb2", "F#3", 60, "61")] == [60, 46, 54, 60, 61]
    assert music.note_name(60) == "C4"
    assert music.scale_classes("A", "minor") == {9, 11, 0, 2, 4, 5, 7}
    assert music.nearest_in_scale(61, music.scale_classes("C", "major")) == 60


def test_chords():
    voiced = music.voice_chords(["Am7", "Fmaj7", "C", "G/B", "Bbm9", "F#dim"])
    expected = [{9, 0, 4, 7}, {5, 9, 0, 4}, {0, 4, 7}, {7, 11, 2}, {10, 1, 5, 8, 0}, {6, 9, 0}]
    assert [{k % 12 for k in keys} for keys in voiced] == expected
    assert voiced[3][0] % 12 == 11 and voiced[3][0] == min(voiced[3])  # the slash bass is lowest
    assert all(abs(a - b) < 9 for x, y in zip(voiced[:3], voiced[1:3]) for a, b in zip(sorted(x), sorted(y)))
    with pytest.raises(ValueError):
        music.voice_chords(["Hm"])


def test_key_detection():
    scale = [(60 + step, 1.0) for step in (0, 2, 4, 5, 7, 9, 11)] + [(60, 3.0), (67, 2.0)]
    assert music.detect_key(scale)[0]["key"] == "C major"


# --- patches ---

def apply(document, patch):
    document = copy.deepcopy(document)
    for op in patch:
        *way, last = [p.replace("~1", "/").replace("~0", "~") for p in op["path"].split("/")[1:]]
        at = document
        for part in way:
            at = at[int(part)] if isinstance(at, list) else at[part]
        if isinstance(at, list):
            if last == "-":
                at.append(op["value"])
            elif op["op"] == "remove":
                del at[int(last)]
            else:
                at[int(last)] = op["value"]
        elif op["op"] == "remove":
            del at[last]
        else:
            at[last] = op["value"]
    return document


def test_patch_reproduces_the_edit():
    old = {"a": [1, {"b": 2, "x/y": 1}, 3], "c": True, "gone": 1, "list": [1, 2, 3, 4]}
    new = {"a": [1, {"b": 5, "x/y": 2}, 3, 4], "c": 1, "new": {"k": []}, "list": [1]}
    patch = client.make_patch(old, new)
    result = apply(old, patch)
    assert result == new and result["c"] is not True
    assert client.make_patch(old, copy.deepcopy(old)) == []


def test_patch_stays_within_lynx_limit():
    old = {"notes": [{"v": i} for i in range(500)]}
    new = {"notes": [{"v": i + 1} for i in range(500)]}
    patch = client.make_patch(old, new)
    assert len(patch) <= 128 and apply(old, patch) == new


# --- files ---

def test_paths(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        render.allowed("song.wav")
    (tmp_path / "in").mkdir()
    (tmp_path / "in/x.wav").write_bytes(b"")
    (tmp_path / "in/link").symlink_to(tmp_path)
    monkeypatch.setenv("LYNX_MCP_ALLOWED_PATHS", str(tmp_path / "in"))
    assert render.output_path(str(tmp_path / "in/new.wav"), False, render.FORMATS)
    for bad in (tmp_path / "out.wav", tmp_path / "in/../out.wav", tmp_path / "in/link/out.wav", tmp_path / "in/x.wav", tmp_path / "in/x.exe"):
        with pytest.raises(ValueError):
            render.output_path(str(bad), False, render.FORMATS)


def test_single_track_render_cuts_feeders_loose():
    mixer = [{"name": "Master"}, {"name": "Kick", "sends": [[2, 0.0], [4, 1.0]]}, {"name": "Bass"},
             {"name": "Sub", "sends": [[1, 1.0]]}, {"name": "Other"}]
    alone = render.isolate(mixer, 2)
    assert alone[1]["toMaster"] is False and alone[1]["sends"] == [[2, 0.0]]
    assert alone[3]["toMaster"] is False and alone[2] == mixer[2] and alone[4] == mixer[4]
    assert "toMaster" not in mixer[1]


# --- exports to FL Studio ---

def make_flp(path, notes, samples=(), muted=(), inserts=4):
    """notes: {pattern: [channel, ...]}, both from 0."""
    def long(event, body):
        size, length = b"", len(body)
        while length > 127:
            size += bytes([length & 127 | 128])
            length >>= 7
        return bytes([event]) + size + bytes([length]) + body
    body = b"\x09\x01"
    for pattern, channels in notes.items():
        body += struct.pack("<BH", 65, pattern + 1)
        body += long(224, b"".join(struct.pack("<IHHIHH8x", 0, 16384, c, 240, 60, 0) for c in channels))
    for i, sample in enumerate(samples):
        body += struct.pack("<BH", 64, i) + long(196, (sample + "\0").encode("utf-16-le"))
    for i in range(inserts):
        body += long(236, struct.pack("<III", 0, 0x44 if i in muted else 0x4C, 0))
    path.write_bytes(b"FLhd" + struct.pack("<IHHH", 6, 0, 2, 960) + b"FLdt" + struct.pack("<I", len(body)) + body)
    return path


SONG = {"channels": [{"name": "Kick", "instrument": "sampler", "mixer": 1}, {"name": "Lead", "instrument": "synth", "mixer": 2}],
        "patterns": [{"name": "A", "notes": [[0, 240, 0, 60, 1.0], [0, 240, 1, 60, 1.0], [240, 240, 1, 62, 1.0]]}, {"name": "Empty", "notes": []}],
        "mixer": [{"name": "Master"}, {"name": "Drums"}, {"name": "Lead", "toMaster": False, "sends": [[3, 1.0]]},
                  {"name": "Bus", "effects": [{"kind": "reverb", "on": True}, {"kind": "delay", "on": False}]}]}


def test_flp_with_everything(tmp_path):
    (tmp_path / "kick.wav").write_bytes(b"x")
    flp = flstudio.read_flp(make_flp(tmp_path / "x.flp", {0: [0, 1, 1]}, [str(tmp_path / "kick.wav"), "%FLStudioFactoryData%/x.wav"]))
    assert flp["notes"] == {0: {0: 1, 1: 2}} and flp["muted"] == set()
    assert flstudio.compare(SONG, flp) == {"notes_lost": [], "tracks_as_audio": [], "files_missing": []}


def test_flp_with_losses(tmp_path):
    """What went wrong before: a synth's notes gone, a track muted under its own recording, and that recording deleted."""
    gone = str(tmp_path / "gone.wav")
    found = flstudio.compare(SONG, flstudio.read_flp(make_flp(tmp_path / "x.flp", {0: [0] * 200}, [gone], muted={3})))
    assert found["notes_lost"] == [{"channel": "Lead", "index": 1, "notes_missing": 2, "patterns": ["A"]}]
    assert found["tracks_as_audio"] == [{"track": "Bus", "index": 3, "effects": ["reverb"], "channels": ["Lead"]}]
    assert found["files_missing"] == [gone]


def test_tracks_the_user_muted_are_not_losses(tmp_path):
    flp = flstudio.read_flp(make_flp(tmp_path / "x.flp", {0: [0, 1, 1]}, muted={1, 3}))
    mixer = [dict(t) for t in SONG["mixer"]]
    mixer[2]["solo"] = True
    assert flstudio.compare({**SONG, "mixer": mixer}, flp)["tracks_as_audio"] == []


@pytest.mark.parametrize("damage", [lambda d: b"RIFF" + d[4:], lambda d: d[:-5], lambda d: b"", lambda d: d[:16]])
def test_broken_flp(tmp_path, damage):
    path = make_flp(tmp_path / "x.flp", {0: [0]})
    path.write_bytes(damage(path.read_bytes()))
    with pytest.raises(client.LynxError):
        flstudio.read_flp(path)


def test_only_a_pure_effect_return_is_muted():
    mixer = [{"name": "Master"}, {"name": "Drums", "sends": [[2, 0.5]]}, {"name": "Reverb", "effects": [{"kind": "reverb"}]}]
    song = {"channels": [{"mixer": 1}], "mixer": mixer}
    assert flstudio._only_returns(song, {2: {0}}) == [2]
    assert flstudio._only_returns(song, {2: set()}) == []  # its effect stays
    mixer[1]["toMaster"] = False  # now a group: muting it would silence the drums
    assert flstudio._only_returns(song, {2: {0}}) == []


def test_remarks():
    report = "ok\n\nExported exactly (1)\n  - Tempo\n\nReplaced by an FL plugin (1)\n  - Limiter\n\nLeft out (1)\n  - Reverb\n"
    assert flstudio.remarks(report) == ["Limiter", "Reverb"]


def test_export_writes_in_place(tmp_path, monkeypatch):
    """The .flp holds the full paths of the audio beside it, so LYNX itself must write to the final folder."""
    target = tmp_path / "Song.flp"
    monkeypatch.setattr(render, "settings_dir", lambda: tmp_path / "none")

    def works(arguments, env, produced):
        assert arguments[0] == "--export-flp" and arguments[2] == str(target) and produced == target
        assert not target.exists()  # an old file must not pass for a new one
        target.write_text("new")
        (tmp_path / "Song.flp.txt").write_text("ok")
    monkeypatch.setattr(render, "run", works)
    assert render.convert({}, target) == "ok" and target.read_text() == "new"
    assert not (tmp_path / "Song.flp.txt").exists()

    def fails(arguments, env, produced):
        target.write_text("half")
        raise client.LynxError("no")
    monkeypatch.setattr(render, "run", fails)
    with pytest.raises(client.LynxError):
        render.convert({}, target)
    assert target.read_text() == "new"


def test_placeholder_keeps_the_channel_but_not_its_sound():
    channel = {"name": "Lead", "instrument": "synth", "volume": 0.6, "mixer": 2, "uid": "7", "synthSettings": {}, "modelParams": ""}
    assert flstudio._placeholder(channel) == {"name": "Lead", "instrument": "sampler", "volume": 0.6, "mixer": 2, "uid": "7"}
