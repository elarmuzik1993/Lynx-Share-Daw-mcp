"""End to end: an MCP client talks to the server over stdio, which drives a real LYNX in a throwaway profile.

The user's own LYNX, settings and projects are never touched: LYNX_PROFILE_DIR points everything elsewhere.
"""
import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from lynx_mcp import audio, flstudio
from lynx_mcp.client import settings_dir
from lynx_mcp.render import lynx_binary, render

try:
    BINARY = lynx_binary()
except Exception:
    BINARY = None
pytestmark = [pytest.mark.live, pytest.mark.skipif(BINARY is None, reason="LYNX is not installed")]


@contextlib.contextmanager
def running_lynx(profile, project=None):
    # A new profile knows no plugins until it has scanned them, so start from a copy of the user's list.
    known = settings_dir() / "plugins.xml"
    if known.is_file():
        (profile / "LYNX").mkdir()
        shutil.copy2(known, profile / "LYNX/plugins.xml")
    # What preview plays goes to a file here, not to the speakers.
    player = profile / "player.py"
    player.write_text(f"import shutil, sys, time\nshutil.copy(sys.argv[1], {str(profile / 'heard.wav')!r})\ntime.sleep(20)\n")
    env = {**os.environ, "LYNX_PROFILE_DIR": str(profile), "LYNX_TEST_MODE": "1", "LYNX_CONTROL_ENABLED": "1",
           "LYNX_MCP_PLAYER": shlex.join([sys.executable, str(player)])}
    app = subprocess.Popen([str(BINARY), *([str(project)] if project else [])], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    record = profile / "LYNX/control/connection.json"
    deadline = time.monotonic() + 40
    while not record.exists() and time.monotonic() < deadline:
        time.sleep(0.2)
    try:
        yield env
    finally:
        app.terminate()
        try:
            app.wait(10)
        except subprocess.TimeoutExpired:
            app.kill()


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    with running_lynx(tmp_path_factory.mktemp("profile")) as env:
        yield env


class Tools:
    """Calls tools through a real MCP session, one session per test."""
    def __init__(self, env):
        self.env = env

    def run(self, script):
        async def main():
            server = StdioServerParameters(command=sys.executable, args=["-m", "lynx_mcp"], env=self.env)
            async with stdio_client(server) as (r, w), ClientSession(r, w) as session:
                await session.initialize()

                async def call(tool, /, _fails=False, **arguments):
                    reply = await session.call_tool(tool, arguments)
                    text = "".join(getattr(c, "text", "") for c in reply.content)
                    assert bool(reply.isError) == _fails, f"{tool}: {text}"
                    return text if _fails else json.loads(text)
                await script(call)
        anyio.run(main)


async def enough_tracks(call):
    if (await call("get_project"))["mixer_track_count"] < 25:
        assert (await call("add_mixer_tracks", total=24))["tracks"] == 24


@pytest.fixture
def tools(env):
    return Tools(env)


def test_song_from_nothing(tools, tmp_path):
    async def script(call):
        assert (await call("get_status"))["connected"]
        await call("set_project", bpm=120, title="Test song", swing=0.1)
        await call("set_project", swing=0)
        drums = await call("add_pattern", name="Drums")
        await call("write_drums", pattern="Drums", lanes={"Kick": "X---x---x---x---", "Hat": "o-x-o-x-o-x-o-x-", "Snare": "----x-------x---"})
        bass = await call("add_channel", instrument="3x Osc", name="Bass", mixer_track=6)
        assert bass["mixer_track"] == 6
        await call("add_pattern", name="Harmony")
        chords = await call("write_chords", pattern="Harmony", channel="Synth", chords=["Am7", "Fmaj7", "C", "G/B"], beats_each=4)
        assert len(chords["voicings"]) == 4
        await call("write_notes", pattern="Harmony", channel="Bass", notes=[
            {"key": k, "start": i * 4, "length": 3.5} for i, k in enumerate(["A1", "F1", "C2", "G1"])])
        laid = await call("arrange_song", sections=[{"name": "Intro", "bars": 2, "patterns": ["Drums"]},
                                                    {"name": "Verse", "bars": 4, "patterns": ["Drums", "Harmony"]}])
        assert laid["ends_at_beat"] == 24 and "sections_not_named" not in laid, laid
        project = await call("get_project")
        assert project["song_length_bars"] == 6 and drums["index"] == 1
        assert (await call("get_playlist"))["sections"] == [{"name": "Intro", "start": 0, "length": 8}, {"name": "Verse", "start": 8, "length": 16}]
        harmony = await call("analyze_harmony", pattern="Harmony")
        assert harmony["likely_keys"][0]["key"] in ("A minor", "C major", "F major")
        read = await call("analyze_harmony", pattern="Harmony", key="A minor")
        assert read["progression"] == "Am7 | Fmaj7 | C | G" and read["numerals"] == "i7 | VImaj7 | III | VII", read
        # Drums share the song but not the harmony.
        assert "no pitched notes" in await call("analyze_harmony", _fails=True, pattern="Drums")
        fit = await call("check_bass", bass_pattern="Harmony", bass_channel="Bass", key="A minor")
        assert fit["roles"] == {"root": 4} and fit["notes_to_check"] == [], fit
        await call("add_pattern", name="Wrong bass")
        await call("write_notes", pattern="Wrong bass", channel="Bass", notes=[{"key": "A1", "start": 0, "length": 2}, {"key": "Bb1", "start": 2, "length": 2}])
        fit = await call("check_bass", bass_pattern="Wrong bass", bass_channel="Bass", chords_pattern="Harmony", chords_channels=["Synth"])
        assert fit["bass_notes"] == 8 and fit["notes_to_check"][0]["verdict"] == "clash" and fit["notes_to_check"][0]["nearest_chord_note"] == "A1", fit
        mix = await call("measure_mix", target="spotify")
        assert not mix["silent"] and 11.5 < mix["seconds"] < 20, mix
        sections = (await call("measure_sections"))["sections"]
        assert [s["name"] for s in sections] == ["Intro", "Verse"]
        rows = {t["name"]: t for t in (await call("measure_mixer_tracks"))["tracks"]}
        assert rows["Insert 2"] == {"index": 2, "name": "Insert 2", "silent": True}  # the Clap plays nothing
        assert not rows["Insert 6"]["silent"] and rows["Insert 6"]["bands_db"]["bass"] > rows["Insert 6"]["bands_db"]["air"]
        out = await call("render_audio", path=str(tmp_path / "song.wav"), master_to_lufs=-14)
        assert out["integrated_lufs"] == pytest.approx(-14, abs=1), out
        assert "already exists" in await call("render_audio", _fails=True, path=str(tmp_path / "song.wav"))
        for name in ("song.mp3", "song.flac"):
            assert (await call("render_audio", path=str(tmp_path / name)))["bytes"] > 10000
        assert (await call("export_project", path=str(tmp_path / "song.dawproject")))["bytes"] > 1000
        stems = await call("render_stems", folder=str(tmp_path))
        assert len(stems["files"]) == 5 and stems["silent_tracks_skipped"] == ["Insert 2"], stems
        copy = await call("save_project_copy", path=str(tmp_path / "copy.lynx"))
        assert json.loads((tmp_path / "copy.lynx").read_text())["info"]["title"] == "Test song" and copy["bytes"] > 1000
    tools.run(script)


def test_export_to_fl_studio(tools, tmp_path):
    async def script(call):
        await call("add_pattern", name="Tune")
        await call("write_drums", pattern="Tune", lanes={"Kick": "x---x---x---x---", "Hat": "x-x-x-x-x-x-x-x-"})
        await call("write_notes", pattern="Tune", channel="Synth", notes=[{"key": "C2", "start": 0, "length": 2}, {"key": "G2", "start": 2, "length": 2}])
        await call("place_pattern", pattern="Tune", start=0)
        await call("set_channel", channel="Synth", mixer_track=5)
        await call("add_effect", track=5, effect="Reverb")
        # The tests share one project, so what the .flp should hold is read from it.
        await call("save_project_copy", path=str(tmp_path / "now.lynx"))
        project = json.loads((tmp_path / "now.lynx").read_text())
        notes = [n for p in project["patterns"] for n in p.get("notes", [])]
        lead = next(i for i, c in enumerate(project["channels"]) if c["name"] == "Synth")
        flp = tmp_path / "song.flp"

        made = await call("export_project", path=str(flp))
        assert made["notes_in_file"] == len(notes) >= 14 and made["check"] == "passed" and "notes_lost" not in made and "tracks_as_audio" not in made, made
        synth = next(c for c in made["placeholders"] if c["channel"] == "Synth")
        assert synth["was"] == "synth" and synth["notes"] == sum(n[2] == lead for n in notes) >= 2
        assert any("reverb" in e["effects"] for e in made["effects_left_out"])
        read = flstudio.read_flp(flp)
        assert read["muted"] == {i for i, t in enumerate(project["mixer"]) if t.get("muted")}
        assert [p.name for p in tmp_path.glob("song*")] == ["song.flp"]  # nothing else to keep with it
        assert "already exists" in await call("export_project", _fails=True, path=str(flp))

        made = await call("export_project", path=str(tmp_path / "sound.flp"), sound_as_audio=True)
        assert any(r["channel"] == "Synth" for r in made["notes_lost"]) and made["check"] == "passed"
        sounds = flstudio.read_flp(tmp_path / "sound.flp")["samples"]
        assert any("sound audio" in s for s in sounds) and all(os.path.isfile(s) for s in sounds if s)
        assert (await call("export_project", path=str(tmp_path / "phone.flm")))["bytes"] > 1000
    tools.run(script)


def test_levels_and_pitch_are_what_lynx_plays(tools):
    async def script(call):
        await call("add_channel", instrument="3x Osc", name="Tone", mixer_track=8)
        await call("add_pattern", name="Tone")
        await call("write_notes", pattern="Tone", channel="Tone", notes=[{"key": "A4", "start": 0, "length": 8}])

        async def level():
            return (await call("measure_mixer_tracks", tracks=[8], pattern="Tone", start=1, end=6))["tracks"][0]["rms_db"]
        await call("set_mixer_track", track=8, volume_db=0)
        unity = await level()
        assert (await call("set_mixer_track", track=8, volume_db=-9))["volume_db"] == pytest.approx(-9, abs=0.05)
        assert await level() - unity == pytest.approx(-9, abs=0.15)
        await call("set_mixer_track", track=8, change_db=9)
        await call("set_channel", channel="Tone", volume_db=0)
        loud = await level()
        await call("set_channel", channel="Tone", volume_db=-12)
        assert await level() - loud == pytest.approx(-12, abs=0.3)
        spectrum = (await call("measure_mix", pattern="Tone", start=1, end=6))["spectrum"]
        assert any(abs(p["hz"] - 440) < 8 for p in spectrum["strongest_hz"]), spectrum
    tools.run(script)


def test_notes(tools):
    async def script(call):
        await call("add_pattern", name="Notes")
        await call("write_notes", pattern="Notes", channel="Synth", notes=[
            {"key": "C4", "start": 0.02, "length": 0.5}, {"key": "C#4", "start": 1.03, "length": 0.5, "velocity": 0.5}, {"key": 67, "start": 1.97, "length": 1}])
        await call("quantize_notes", pattern="Notes", grid=0.5)
        await call("transform_notes", pattern="Notes", snap_to_scale="C major", transpose=0, legato=True)
        notes = (await call("get_notes", pattern="Notes"))["notes"]
        assert [(n["name"], n["start"], n["length"]) for n in notes] == [("C4", 0, 1), ("C4", 1, 1), ("G4", 2, 1)]
        await call("copy_notes", pattern="Notes", to_start=4, start=0, end=4, times=2)
        await call("transform_notes", pattern="Notes", start=4, transpose=12, velocity_from=0.2, velocity_to=1.0)
        notes = (await call("get_notes", pattern="Notes", start=4))["notes"]
        assert [n["start"] for n in notes] == [4, 5, 6, 8, 9, 10] and notes[0]["velocity"] == 0.2 and notes[-1]["velocity"] == 1
        await call("humanize_notes", pattern="Notes", seed=1)
        assert (await call("delete_notes", pattern="Notes", keys=["G4"]))["deleted"] == 1
        await call("undo")
        assert (await call("get_notes", pattern="Notes"))["count"] == 9
        await call("clone_pattern", pattern="Notes", name="Notes B")
        assert (await call("set_pattern", pattern="Notes B", length_bars=4))["length_beats"] == 16
        assert "no pattern called" in await call("get_notes", _fails=True, pattern="Nope")
    tools.run(script)


def test_mixing(tools):
    async def script(call):
        limiter = await call("add_effect", track=2, effect="Parametric EQ")
        assert limiter["parameters"]
        await call("add_effect", track=2, effect="Compressor", position=0)
        chain = (await call("get_mixer", track=2))["effects"]
        assert [e["name"] for e in chain] == ["Compressor", "Parametric EQ"]
        before = (await call("get_parameters", track=2, slot="Compressor", query="Threshold"))["parameters"][0]
        shown = await call("find_parameter_value", track=2, slot="Compressor", parameter="Threshold", wanted=-18)
        assert "18" in shown["shows"], shown
        await call("undo")  # the search leaves one step
        assert (await call("get_parameters", track=2, slot="Compressor", query="Threshold"))["parameters"][0] == before
        assert "put back" in await call("find_parameter_value", _fails=True, track=2, slot="Compressor", parameter="Threshold", wanted=500)
        assert (await call("get_parameters", track=2, slot="Compressor", query="Threshold"))["parameters"][0] == before
        await call("set_effect", track=2, slot="Compressor", on=False, mix=0.5)
        first = (await call("get_mixer", track=2))["effects"][0]
        assert first["on"] is False and first["mix"] == 0.5
        assert len((await call("remove_effect", track=2, slot="Parametric EQ"))["effects"]) == 1
        await call("set_track_eq", track=2, low_db=-6, high_hz=6000)
        assert (await call("get_mixer", track=2))["eq"][0]["gain_db"] == -6
        await call("set_mixer_track", track=9, name="Reverb", color="#3366FF", stereo_separation=0.2)
        await call("set_send", source=2, destination="Reverb", level_db=-12, pre_fader=True)
        send = (await call("get_mixer", track=2))["sends"][0]
        assert send["to"] == "Reverb" and send["level_db"] == pytest.approx(-12, abs=0.05) and send["pre_fader"]
        await call("set_send", source="Reverb", destination=2, _fails=True)  # a feedback loop
        await call("set_send", source=2, destination="Reverb", remove=True)
        bus = await call("create_bus", name="Drum Bus", sources=[1, 3])
        strip = await call("get_mixer", track="Drum Bus")
        assert len(strip["receives_from"]) == 2 and not (await call("get_mixer", track=1))["to_master"], bus
        side = await call("setup_sidechain", trigger=1, ducked=5)
        ducked = (await call("get_mixer", track=5))["effects"][side["slot"]]
        assert ducked["sidechain_from"] == (await call("get_mixer", track=1))["name"]
    tools.run(script)


def test_playlist_and_automation(tools):
    async def script(call):
        await call("add_channel", instrument="3x Osc", name="Fade", mixer_track=10)
        await call("add_pattern", name="Fade")
        await call("write_notes", pattern="Fade", channel="Fade", notes=[{"key": "A3", "start": 0, "length": 16}])
        made = await call("place_pattern", pattern="Fade", start=200, track=12)
        clip = made["created"][0]
        await call("edit_clips", clip_ids=[clip], move_beats=-100, track=13)
        copies = await call("duplicate_clips", clip_ids=[clip], offset_beats=16, times=2)
        assert len(copies["created"]) == 2
        await call("remove_clips", clip_ids=copies["created"])
        await call("automate", control="mixer_volume", target=10, points=[[0, 0], [16, -24]], start=100)
        rows = [(await call("measure_mixer_tracks", tracks=[10], start=a, end=a + 1))["tracks"][0]["rms_db"] for a in (100.5, 114.5)]
        assert rows[0] - rows[1] > 14, rows
        assert (await call("list_automations"))["automations"][0]["clips"] == 1
        await call("add_marker", beat=100, name="Drop")
        await call("add_marker", beat=64, name="Waltz", time_signature="3/4")
        assert [m["name"] for m in (await call("get_playlist"))["markers"]] == ["Waltz", "Drop"]
        await call("remove_marker", name="Waltz")
        await call("set_loop", start=100, end=116)
        await call("set_playlist_track", track=13, name="Fades")
        seen = await call("get_playlist", track=13)
        assert seen["loop"] == [100, 116] and {"index": 13, "name": "Fades", "muted": False} in seen["tracks"] and len(seen["clips"]) == 1
        await call("set_loop", mode="clear")
    tools.run(script)


def test_transport_and_refusals(tools):
    async def script(call):
        assert (await call("play", mode="song"))["playing"]
        assert "stop" in (await call("add_effect", _fails=True, track=4, effect="Reverb")).lower()
        assert (await call("stop"))["playing"] is False
        assert "already running" in await call("launch_lynx", _fails=True)
        before = (await call("read_project_json", path="/bpm"))["value"]
        await call("edit_project_json", patch=[{"op": "test", "path": "/bpm", "value": before}, {"op": "replace", "path": "/bpm", "value": 99}])
        assert (await call("get_status"))["bpm"] == 99
        await call("undo")
        assert (await call("get_status"))["bpm"] == before
        await call("edit_project_json", _fails=True, patch=[{"op": "replace", "path": "/channels/0/mixer", "value": 9999}])
        assert "Several" in await call("add_effect", _fails=True, track=4, effect="Fruity")
    tools.run(script)


def test_routing_is_heard(tools):
    async def script(call):
        for name, track in (("Pulse", 11), ("Pad", 12)):
            await call("add_channel", instrument="3x Osc", name=name, mixer_track=track)
        await call("add_pattern", name="Duck")
        await call("write_notes", pattern="Duck", channel="Pad", notes=[{"key": "A3", "start": 0, "length": 8}])
        await call("write_notes", pattern="Duck", channel="Pulse", notes=[{"key": "A2", "start": 4, "length": 4}])

        async def pad(start):
            return (await call("measure_mixer_tracks", tracks=[12], pattern="Duck", start=start, end=start + 2))["tracks"][0]["rms_db"]
        before = await pad(1), await pad(5)
        side = await call("setup_sidechain", trigger=11, ducked=12)
        await call("set_parameters", track=12, slot=side["slot"], values={"Comp. threshold": 0.2, "Ratio": 1.0})
        after = await pad(1), await pad(5)
        assert after[0] == pytest.approx(before[0], abs=0.5), (before, after)  # untouched while the trigger rests
        assert after[1] < before[1] - 3, (before, after)                       # ducked while it plays
        # a track fed by a send holds the sent signal only, not the source's own path to the Master
        await call("set_send", source=12, destination=15, level_db=-12)
        sent = (await call("measure_mixer_tracks", tracks=[15], pattern="Duck", start=1, end=3))["tracks"][0]["rms_db"]
        assert sent == pytest.approx(before[0] - 12, abs=0.2)
        await call("set_send", source=12, destination=15, remove=True)
        # a bus passes its sources on at the same level
        alone = (await call("measure_mix", pattern="Duck", start=1, end=3))["rms_db"]
        await call("create_bus", name="Pads", sources=[12], track=13)
        assert (await call("measure_mix", pattern="Duck", start=1, end=3))["rms_db"] == pytest.approx(alone, abs=0.2)
    tools.run(script)


@pytest.mark.skipif(sys.platform != "darwin", reason="uses a plugin that comes with macOS")
def test_hosted_plugin_is_in_the_render(tools):
    async def script(call):
        if (await call("list_effects", query="AUGraphicEQ"))["effects"]:
            slot = (await call("add_effect", track=15, effect="AUGraphicEQ"))["slot"]
            bands = (await call("get_parameters", track=15, slot=slot, query="Number of Bands"))["parameters"][0]
            assert bands["steps"] == 2
            for asked, value in ((0.3, 0), (0.6, 1)):  # LYNX refuses both as they are
                done = await call("set_parameters", track=15, slot=slot, values={"Number of Bands": asked})
                assert done["parameters"][0]["value"] == value
        found = [e for e in (await call("list_effects", query="AULowpass"))["effects"]]
        if not found:
            pytest.skip("AULowpass is not in LYNX's plugin list")
        await call("add_channel", instrument="3x Osc", name="Bright", mixer_track=14)
        await call("add_pattern", name="Bright")
        await call("write_notes", pattern="Bright", channel="Bright", notes=[{"key": "A5", "start": 0, "length": 8}])

        async def level():
            return (await call("measure_mixer_tracks", tracks=[14], pattern="Bright", start=1, end=6))["tracks"][0]["rms_db"]
        before = await level()
        await call("add_effect", track=14, effect=found[0]["id"])
        shown = await call("find_parameter_value", track=14, slot=0, parameter="0", wanted=440)
        # Below the 880 Hz note but not far below: quieter, not silent, so a plugin that failed to load cannot pass.
        assert before - 45 < await level() < before - 6, (before, shown)
    tools.run(script)


def test_deleting_leaves_the_rest_sounding_the_same(tools):
    async def script(call):
        await enough_tracks(call)
        plugin = [i for i in (await call("list_instruments", query="DLSMusicDevice"))["instruments"]]
        for name, instrument, track in (("Del1", "3x Osc", 16), ("Keep1", "3x Osc", 17), ("Del2", "Synth", 18),
                                        ("Keep2", plugin[0]["id"] if plugin else "3x Osc", 19)):
            await call("add_channel", instrument=instrument, name=name, mixer_track=track)
        for name, channels in (("Gone", ["Del1", "Keep1"]), ("Stays", ["Del1", "Keep1", "Del2", "Keep2"])):
            await call("add_pattern", name=name)
            for i, c in enumerate(channels):
                await call("write_notes", pattern=name, channel=c, notes=[{"key": 57 + 3 * i, "start": 0, "length": 8}])
        await call("place_pattern", pattern="Gone", start=300, track=30)
        await call("place_pattern", pattern="Stays", start=308, track=31)
        await call("automate", control="channel_volume", target="Del2", points=[[0, 0], [8, -20]], start=308, playlist_track=32)
        await call("automate", control="channel_volume", target="Keep1", points=[[0, 0], [8, -20]], start=308, playlist_track=33)

        async def levels():
            rows = []
            for a, b in ((308, 310), (313, 315)):
                rows += (await call("measure_mixer_tracks", tracks=[17, 19], start=a, end=b))["tracks"]
            return [r["rms_db"] for r in rows]
        before, project = await levels(), await call("get_project")
        assert before[0] - before[2] > 5, before  # the automation is heard
        first = await call("delete_channel", channel="Del1")
        assert first["notes_removed"] == 2
        second = await call("delete_channel", channel="Del2")
        assert second["automations_removed"] == 1 and second["clips_removed"] == 1
        assert (await call("delete_pattern", pattern="Gone"))["clips_removed"] == 1
        assert await levels() == pytest.approx(before, abs=0.3)
        after = await call("get_project")
        assert len(after["channels"]) == len(project["channels"]) - 2 and len(after["patterns"]) == len(project["patterns"]) - 1
        for _ in range(3):  # each deletion is one undo step
            await call("undo")
        assert await call("get_project") == {**project, "can_redo": True}
    tools.run(script)


def test_synth_and_arpeggiator_are_heard(tools):
    async def script(call):
        await enough_tracks(call)
        await call("add_channel", instrument="Synth", name="Shape", mixer_track=20)
        await call("add_pattern", name="Shape")
        await call("write_notes", pattern="Shape", channel="Shape", notes=[{"key": k, "start": 0, "length": 8} for k in ("A3",)])

        async def heard(start=1, end=6):
            return (await call("measure_mixer_tracks", tracks=[20], pattern="Shape", start=start, end=end))["tracks"][0]
        for preset in ("bass", "sub", "pluck", "pad", "lead", "organ"):
            assert (await call("shape_synth", channel="Shape", preset=preset))["oscillators"]
            assert not (await heard(0, 2))["silent"], preset
        await call("shape_synth", channel="Shape", preset="init", cutoff_hz=12000)
        bright = await heard()
        done = await call("shape_synth", channel="Shape", cutoff_hz=300, oscillators=[{"wave": "saw", "octave": -1}])
        assert done["cutoff_hz"] == 300 and done["oscillators"][0]["octave"] == -1
        dark = await heard()
        assert dark["bands_db"]["high_mids"] < bright["bands_db"]["high_mids"] - 20, (bright, dark)
        assert (await call("shape_synth", channel="Shape"))["cutoff_hz"] == 300  # only reports
        await call("shape_synth", channel="Shape", preset="init")
        assert "synthSettings" not in (await call("read_project_json", path=f"/channels/{len((await call('get_project'))['channels']) - 1}"))["value"]
        steady = await heard()
        await call("set_arpeggiator", channel="Shape", direction="up", octaves=2, step=0.5, gate=0.3)
        assert (await heard())["crest_factor_db"] > steady["crest_factor_db"] + 2
        await call("set_arpeggiator", channel="Shape", direction="off")
        assert (await heard())["rms_db"] == pytest.approx(steady["rms_db"], abs=0.2)
        assert "Synth" in await call("shape_synth", _fails=True, channel="Kick", preset="bass")
    tools.run(script)


def test_preview_and_mix_check(tools, env):
    async def script(call):
        await enough_tracks(call)
        await call("add_channel", instrument="Synth", name="Low A", mixer_track=21)
        await call("add_channel", instrument="Synth", name="Low B", mixer_track=22)
        await call("add_pattern", name="Clash")
        for name in ("Low A", "Low B"):
            await call("shape_synth", channel=name, preset="sub")
            await call("write_notes", pattern="Clash", channel=name, notes=[{"key": "A2", "start": 0, "length": 8}])
        bpm = (await call("get_status"))["bpm"]
        shown = await call("preview", pattern="Clash", start=2, end=6, tracks=["Insert 21"])
        assert shown["seconds"] == pytest.approx(4 * 60 / bpm, abs=0.02)
        file = os.path.join(env["LYNX_PROFILE_DIR"], "heard.wav")
        for _ in range(50):
            if os.path.exists(file) and os.path.getsize(file) > 1000:
                break
            await anyio.sleep(0.1)
        await anyio.sleep(0.2)
        sound, rate = audio.read_wav(file)
        assert len(sound) / rate == pytest.approx(shown["seconds"], abs=0.02)
        assert (await call("get_status"))["playing"] is False  # LYNX's own transport stays put
        assert (await call("stop_preview"))["was_playing"] and not (await call("stop_preview"))["was_playing"]
        assert "silent" in await call("preview", _fails=True, pattern="Clash", tracks=["Insert 1"])
        report = await call("check_mix", pattern="Clash")
        assert any(p["about"] == "Insert 21 + Insert 22" for p in report["problems"]), report
    tools.run(script)


def test_samples_in_a_copy(tools, tmp_path):
    async def script(call):
        tone = tmp_path / "Tone 330.wav"
        import numpy as np
        audio.write_wav(tone, 0.5 * np.sin(2 * np.pi * 330 * np.arange(48000) / 48000)[:, None], 48000)
        assert (await call("find_sounds", query="tone", folder=str(tmp_path)))["found"] == 1
        copy = tmp_path / "with samples.lynx"
        project = await call("get_project")
        done = await call("add_samples", save_as=str(copy), samples=[{"path": str(tone), "name": "Hit"}, {"path": str(tone), "name": "Clip", "at": 400}])
        assert len(done["added"]) == 2 and await call("get_project") == project
        assert "already exists" in await call("add_samples", _fails=True, save_as=str(copy), samples=[{"path": str(tone)}])
        # LYNX itself loads the copy and plays the clip.
        document = json.loads(copy.read_text())
        clip = done["added"][1]
        document["playlist"] = [row for row in document["playlist"] if row[5] == 1 and row[6] == clip["index"]]
        document["playlist"][0][2] = 0
        document.pop("loop", None)
        render(document, tmp_path / "clip.wav")
        sound, rate = audio.read_wav(tmp_path / "clip.wav")
        assert audio.spectrum(sound, rate)["strongest_hz"][0]["hz"] == pytest.approx(330, abs=6)
    tools.run(script)


def test_fl_studio_import(tools, tmp_path):
    """LYNX refuses every document edit of a project that holds flAutomationPpq, as an imported .flp does."""
    song, copy = tmp_path / "import.lynx", tmp_path / "editable.lynx"

    async def save(call):
        await call("add_effect", track=14, effect="Compressor")
        await call("save_project_copy", path=str(song))
    tools.run(save)
    document = json.loads(song.read_text())
    document["flAutomationPpq"] = 96
    document["mixer"][14]["effects"][0]["title"] = "My comp"  # LYNX refuses edits of an effect with a title too
    song.write_text(json.dumps(document))

    async def opened(call, name):
        for _ in range(100):
            if (await call("get_status"))["project"] == name:
                return
            await anyio.sleep(0.2)
        raise AssertionError(f"{name} did not open")

    async def refused(call):
        await opened(call, "import")
        assert (await call("set_project", bpm=151))["bpm"] == 151
        both = await call("set_project", bpm=152, title="Not possible")
        assert both["bpm"] == 152 and "FL Studio" in both["rest_not_changed"] and "title" not in both
        track = await call("set_mixer_track", track=1, volume_db=-7, name="Not possible")
        assert track["volume_db"] == pytest.approx(-7, abs=0.05) and track["name"] != "Not possible" and track["rest_not_changed"]
        channel = await call("set_channel", channel=0, volume_db=-5, name="Not possible")
        assert channel["volume_db"] == pytest.approx(-5, abs=0.05) and channel["name"] != "Not possible" and channel["rest_not_changed"]
        assert "editable=true" in await call("set_track_eq", _fails=True, track=1, low_db=-3)
        assert "editable=true" in await call("edit_project_json", _fails=True, patch=[{"op": "replace", "path": "/bpm", "value": 90}])
        assert (await call("save_project_copy", path=str(copy), editable=True))["left_out"] == ["flAutomationPpq"]
    (tmp_path / "a").mkdir()
    with running_lynx(tmp_path / "a", song) as env:
        Tools(env).run(refused)

    async def allowed(call):
        await opened(call, "editable")
        assert (await call("set_track_eq", track=1, low_db=-3))["eq"][0]["gain_db"] == -3
        assert "rest_not_changed" not in await call("set_mixer_track", track=1, name="Possible")
        assert "'My comp'" in await call("set_effect", _fails=True, track=14, slot=0, mix=0.5)
        await call("set_parameters", track=14, slot=0, values={"Threshold": 0.5})
        await call("set_track_eq", track=14, low_db=-3)
    (tmp_path / "b").mkdir()
    with running_lynx(tmp_path / "b", copy) as env:
        Tools(env).run(allowed)
