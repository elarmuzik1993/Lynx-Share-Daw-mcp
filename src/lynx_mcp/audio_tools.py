"""Rendering and measuring. Everything renders a private copy, so the open project never changes."""
from __future__ import annotations

import atexit
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

import numpy as np

from . import audio, flstudio, music
from .client import LynxError
from .core import Ref, limit, lynx, mixer_index, pattern_index, tool
from .render import FORMATS, PROJECTS, SilentRender, allowed, companion, convert, output_path, render

Target = Literal["spotify", "youtube", "tidal", "amazon", "apple_music", "broadcast_ebu", "podcast"]
PARALLEL = 3  # renders at once; each uses several cores already


def _capture(document: dict, pattern: int | None = None, insert: int = 0) -> tuple[np.ndarray, int]:
    with tempfile.TemporaryDirectory(prefix="lynx-mcp-") as folder:
        target = Path(folder) / "audio.wav"
        render(document, target, pattern=pattern, insert=insert, options=("--bits", "32"))
        return audio.read_wav(target)


def _part(sound: np.ndarray, rate: int, document: dict, start: float | None, end: float | None) -> np.ndarray:
    if start is None and end is None:
        return sound
    if any(a["target"][0] == "tempo" for a in document.get("automations", [])):
        raise ValueError("The tempo changes during this song, so beats cannot be turned into seconds; measure the whole song")
    frames = 60 / document["bpm"] * rate
    part = sound[round((start or 0) * frames):None if end is None else round(end * frames)]
    if len(part) < rate * 0.4:
        raise ValueError("That range holds less than 0.4 seconds of audio")
    return part


def _open(pattern: Ref | None) -> tuple[dict, int | None]:
    document, _ = lynx.read_document()
    return document, None if pattern is None else pattern_index(pattern, document)


@tool(reads=True)
def measure_mix(pattern: Ref | None = None, start: float | None = None, end: float | None = None, target: Target | None = None) -> dict:
    """Measure the song (or one pattern) as it would export: LUFS, true peak, dynamics, stereo image and tonal balance.

    start and end (beats) narrow it to a section. target compares it with a destination's loudness.
    """
    document, index = _open(pattern)
    sound, rate = _capture(document, index)
    sound = _part(sound, rate, document, start, end)
    result = {**audio.measure(sound, rate), "spectrum": audio.spectrum(sound, rate)}
    return {**result, "target": _check(result, target)} if target else result


def _check(result: dict, target: str) -> dict:
    lufs, ceiling = audio.TARGETS[target]
    loud = result["integrated_lufs"]
    over = round(result["true_peak_dbtp"] - ceiling, 2)
    return {"destination": target, "target_lufs": lufs, "true_peak_ceiling_dbtp": ceiling,
            "louder_than_target_by_lu": None if loud is None else round(loud - lufs, 2),
            "true_peak_ok": over <= 0, **({"true_peak_over_by_db": over} if over > 0 else {})}


@tool(reads=True)
def measure_mixer_tracks(tracks: list[Ref] | None = None, pattern: Ref | None = None, start: float | None = None, end: float | None = None) -> dict:
    """Measure mixer tracks one by one, after their effects and fader, to find what is loud, masked or clipping.

    Without tracks it measures every track a channel plays through.
    """
    document, index = _open(pattern)
    chosen = [mixer_index(t, document) for t in tracks] if tracks else sorted({c.get("mixer", 0) for c in document["channels"]} - {0})
    if 0 in chosen:
        raise ValueError("Use measure_mix for the Master")
    limit(len(chosen), 1, 40, "The number of tracks")

    def one(number: int) -> dict:
        row = {"index": number, "name": document["mixer"][number]["name"], "silent": True}
        try:
            sound, rate = _capture(document, index, number)
        except SilentRender:
            return row
        sound = _part(sound, rate, document, start, end)
        measured = audio.measure(sound, rate)
        row["silent"] = measured["silent"]
        if not measured["silent"]:
            row |= {k: measured[k] for k in ("integrated_lufs", "true_peak_dbtp", "rms_db", "crest_factor_db")}
            row |= {"correlation": measured.get("stereo", {}).get("correlation"), "bands_db": audio.spectrum(sound, rate)["bands_db"]}
        return row
    with ThreadPoolExecutor(PARALLEL) as pool:
        return {"tracks": list(pool.map(one, chosen))}


CLOSE = 4.0  # dB: two tracks this near each other in a band compete for it


def find_problems(master: dict, tracks: list[dict]) -> list[dict]:
    """What a mix engineer would look at first, from measurements alone, worst first."""
    found = []

    def note(level: str, about: str, problem: str, advice: str) -> None:
        found.append({"severity": level, "about": about, "problem": problem, "suggestion": advice})
    peak = master["true_peak_dbtp"]
    if master["full_scale_samples"]:
        note("high", "Master", f"The mix clips: {master['full_scale_samples']} samples at full scale", "Lower the tracks, or put a limiter last on the Master")
    elif peak > -1:
        note("medium", "Master", f"True peak is {peak} dBTP", "Keep it at or below -1 dBTP; streaming codecs add overshoot")
    crest = master["crest_factor_db"]
    if crest is not None and crest < 8:
        note("medium", "Master", f"Little dynamic range (crest factor {crest} dB)", "Ease compression or limiting")
    stereo = master.get("stereo", {})
    if stereo.get("correlation") is not None and stereo["correlation"] < 0.1:
        note("high", "Master", f"Left and right nearly cancel (correlation {stereo['correlation']})", "Check the mix in mono; narrow the widest track")
    if abs(stereo.get("left_minus_right_db") or 0) > 2:
        side = "left" if stereo["left_minus_right_db"] > 0 else "right"
        note("medium", "Master", f"The mix leans {side} by {abs(stereo['left_minus_right_db'])} dB", "Rebalance the pans")
    heard = [t for t in tracks if not t["silent"]]
    for t in heard:
        if t["true_peak_dbtp"] > 0:
            note("medium", t["name"], f"The track peaks at {t['true_peak_dbtp']} dBTP", "Turn it down; exports and some plugins clip above 0")
        if t["correlation"] is not None and t["correlation"] < 0:
            note("high", t["name"], f"The track is out of phase with itself (correlation {t['correlation']})", "It vanishes in mono; reduce its width")
    for t in tracks:
        if t["silent"]:
            note("low", t["name"], "The track is silent in this song", "Check its mute and routing, or ignore it if unused")
    level = {(t["name"], band): t["rms_db"] + db for t in heard for band, db in t["bands_db"].items()}
    for i, a in enumerate(heard):
        for b in heard[i + 1:]:
            for band in ("sub", "bass", "low_mids"):
                one, two = level[a["name"], band], level[b["name"], band]
                # Only where the band matters to both tracks and to the mix.
                if abs(one - two) <= CLOSE and min(a["bands_db"][band], b["bands_db"][band]) > -9 and max(one, two) > master["rms_db"] - 18:
                    note("medium", f"{a['name']} + {b['name']}", f"Both are strong in the {band.replace('_', ' ')} ({one:.0f} and {two:.0f} dB)",
                         "Cut one of them there with EQ, or duck it with setup_sidechain")
    return sorted(found, key=lambda f: ("high", "medium", "low").index(f["severity"]))


@tool(reads=True)
def check_mix(pattern: Ref | None = None, start: float | None = None, end: float | None = None) -> dict:
    """Look the whole mix over for problems: clipping, phase, balance, lost dynamics, and tracks that mask each other in the lows.

    Renders the mix and every track, so it takes a while on a big song; start and end (beats) narrow what is measured.
    The findings come from measurements, not from hearing: treat them as places to look.
    """
    document, index = _open(pattern)
    sound, rate = _capture(document, index)
    master = audio.measure(_part(sound, rate, document, start, end), rate)
    tracks = measure_mixer_tracks(None, pattern, start, end)["tracks"]
    problems = find_problems(master, tracks)
    return {"problems": problems, "problem_count": len(problems), "integrated_lufs": master["integrated_lufs"], "true_peak_dbtp": master["true_peak_dbtp"],
            "loudest_tracks": [{"name": t["name"], "lufs": t["integrated_lufs"]} for t in
                               sorted((t for t in tracks if not t["silent"] and t["integrated_lufs"] is not None), key=lambda t: -t["integrated_lufs"])[:8]]}


@tool(reads=True)
def measure_sections(sections: list[dict] | None = None) -> dict:
    """Loudness and tone of each part of the song, e.g. to compare the verse with the chorus. Uses the song's named sections unless given.

    A section is {"name": "Chorus", "start": 32, "length": 32} in beats.
    """
    from .arrange_tools import _arrangement
    document, _ = _open(None)
    if sections is None:
        sections = [{"name": s[2], "start": music.beats(s[0]), "length": music.beats(s[1])} for s in _arrangement(document).get("sections", [])]
    if not sections:
        raise ValueError("The song has no named sections; give them, or name them with set_sections")
    sound, rate = _capture(document)
    rows = []
    for s in sections:
        part = _part(sound, rate, document, s["start"], s["start"] + s["length"])
        m = audio.measure(part, rate)
        rows.append({"name": s["name"], "start": s["start"], **{k: m[k] for k in ("integrated_lufs", "true_peak_dbtp", "crest_factor_db")},
                     "bands_db": audio.spectrum(part, rate)["bands_db"]})
    return {"sections": rows}


@tool(reads=True)
def measure_file(path: str, target: Target | None = None) -> dict:
    """Measure a WAV file on disk, such as a finished master or a reference track."""
    sound, rate = audio.read_wav(allowed(path, exists=True))
    result = {**audio.measure(sound, rate), "sample_rate": rate, "spectrum": audio.spectrum(sound, rate)}
    return {**result, "target": _check(result, target)} if target else result


@tool(reads=True)
def compare_with_reference(reference_path: str) -> dict:
    """Compare the song with a reference WAV: difference in loudness, dynamics, width and in each frequency band."""
    theirs, their_rate = audio.read_wav(allowed(reference_path, exists=True))
    document, _ = _open(None)
    ours, rate = _capture(document)
    a, b = audio.measure(ours, rate), audio.measure(theirs, their_rate)
    x, y = audio.spectrum(ours, rate), audio.spectrum(theirs, their_rate)
    keys = ("integrated_lufs", "true_peak_dbtp", "loudness_range_lu", "crest_factor_db")
    return {"song": {k: a[k] for k in keys}, "reference": {k: b[k] for k in keys},
            "song_minus_reference": {k: round(a[k] - b[k], 2) for k in keys if a[k] is not None and b[k] is not None},
            "bands_song_minus_reference_db": {k: round(x["bands_db"][k] - y["bands_db"][k], 1) for k in x["bands_db"]},
            "side_to_mid_db": {"song": a.get("stereo", {}).get("side_to_mid_db"), "reference": b.get("stereo", {}).get("side_to_mid_db")},
            "note": "Band figures compare each mix's tonal balance; overall loudness is already taken out."}


@tool(reads=True)
def find_silence(path: str | None = None, threshold_db: float = -60, minimum_seconds: float = 0.5) -> dict:
    """Find silent stretches in the song, or in a WAV file."""
    if path:
        sound, rate = audio.read_wav(allowed(path, exists=True))
    else:
        sound, rate = _capture(_open(None)[0])
    return {"seconds": round(len(sound) / rate, 2), "silences": audio.silences(sound, rate, threshold_db, minimum_seconds)}


@tool()
def render_audio(path: str, pattern: Ref | None = None, mixer_track: Ref | None = None, bits: Literal[16, 24, 32] = 24,
                 sample_rate: int | None = None, master_to_lufs: float | None = None, overwrite: bool = False) -> dict:
    """Export the song, a pattern or one mixer track to WAV, FLAC, AIFF, MP3, OGG or M4A, chosen by the file name.

    master_to_lufs applies LYNX's own mastering to that loudness, in the file only. WAV results are measured.
    """
    target = output_path(path, overwrite, FORMATS)
    document, index = _open(pattern)
    options = ["--bits", str(bits), "--wav-info"]
    if bits == 16:
        options += ["--dither", "tpdf"]
    if sample_rate is not None:
        options += ["--rate", str(int(limit(sample_rate, 8000, 384000, "sample_rate")))]
    if master_to_lufs is not None:
        options += ["--master", str(limit(master_to_lufs, -39, -4, "master_to_lufs"))]
    render(document, target, pattern=index, insert=0 if mixer_track is None else mixer_index(mixer_track, document), options=tuple(options))
    result = {"file": str(target), "bytes": target.stat().st_size}
    if target.suffix.lower() == ".wav":
        measured = audio.measure(*audio.read_wav(target))
        result |= {k: measured[k] for k in ("seconds", "integrated_lufs", "true_peak_dbtp", "full_scale_samples")}
    return result


@tool()
def render_stems(folder: str, tracks: list[Ref] | None = None, bits: Literal[16, 24, 32] = 24, overwrite: bool = False) -> dict:
    """Export each mixer track of the song to its own WAV in an existing folder. Stems do not include the Master's effects."""
    where = allowed(folder)
    if not where.is_dir():
        raise ValueError(f"There is no folder at {where}")
    document, _ = _open(None)
    chosen = [mixer_index(t, document) for t in tracks] if tracks else sorted({c.get("mixer", 0) for c in document["channels"]} - {0})
    if not chosen or 0 in chosen:
        raise ValueError("Choose mixer tracks other than the Master")
    names = {n: re.sub(r"[^\w .-]", "_", document["mixer"][n]["name"]) for n in chosen}
    files = {n: output_path(str(where / f"{n:02d} {names[n]}.wav"), overwrite, FORMATS) for n in chosen}

    def one(number: int) -> bool:
        try:
            render(document, files[number], insert=number, options=("--bits", str(bits)))
            return True
        except SilentRender:
            return False
    with ThreadPoolExecutor(PARALLEL) as pool:
        made = dict(zip(chosen, pool.map(one, chosen)))
    return {"files": [str(files[n]) for n in chosen if made[n]],
            "silent_tracks_skipped": [document["mixer"][n]["name"] for n in chosen if not made[n]]}


def _losses(found: dict) -> list[str]:
    return ([f"'{r['channel']}' lacks {r['notes_missing']} notes" for r in found["notes_lost"]]
            + [f"mixer track '{r['track']}' is muted under a recording of it" for r in found["tracks_as_audio"]])


@tool()
def export_project(path: str, sound_as_audio: bool = False, overwrite: bool = False) -> dict:
    """Write a copy of the project for another program: .flp (FL Studio), .flm (FL Studio Mobile) or .dawproject (Bitwig, Studio One, Cubase).

    An .flp keeps every note. FL Studio lacks LYNX's own instruments and most of its effects: such an instrument becomes an
    empty channel (placeholder) with its name, notes and mixer track, on which the user loads a plugin of their own, and such an
    effect is left out. The answer lists both; tell the user. sound_as_audio=true instead keeps LYNX's sound as audio clips,
    whose notes cannot be edited in FL; the clips' folder must then stay beside the file. An .flp is read back and checked.
    """
    target = output_path(path, overwrite, set(PROJECTS))
    fl = target.suffix.lower() == ".flp"
    if sound_as_audio and not fl:
        raise ValueError("sound_as_audio is for .flp files")
    beside = companion(target)
    if beside is not None and beside.exists() and not overwrite:
        raise ValueError(f"{beside} already exists; pass overwrite=true to replace the files in it, or choose another name")
    document = lynx.read_document()[0]
    result: dict = {"file": str(target)}
    expected: dict = {"notes_lost": [], "tracks_as_audio": []}
    if fl:
        expected = flstudio.foresee(document)
        if expected["files_missing"]:
            raise LynxError(f"The project uses files that are not on this computer: {', '.join(expected['files_missing'])}")
        if not sound_as_audio:
            document, changed = flstudio.make_editable(document, expected)
            result |= changed
            expected = flstudio.foresee(document)
            if left := _losses(expected):
                raise LynxError(f"Not exported, because not every note can be kept: in the .flp {'; '.join(left)}. "
                                "sound_as_audio=true exports the song with audio instead")
    report = convert(document, target)
    result["bytes"] = target.stat().st_size
    if beside is not None and beside.is_dir():
        result["audio_folder"] = str(beside)
    if fl:
        flp = flstudio.read_flp(target)
        found = flstudio.compare(document, flp)
        problems = [f"the file {f} is missing" for f in found["files_missing"]]
        problems += [loss for loss in _losses(found) if loss not in _losses(expected)]
        if problems:
            raise LynxError(f"{target} was written but is not complete: {'; '.join(problems)}")
        result |= {"notes_in_file": sum(sum(p.values()) for p in flp["notes"].values()), "check": "passed",
                   **{k: expected[k] for k in ("notes_lost", "tracks_as_audio") if expected[k]}, "remarks": flstudio.remarks(report)}
    return result


# --- hearing it -------------------------------------------------------------------------------------------------

_player: dict = {"process": None, "file": None}
_player_lock = threading.Lock()


def _player_command() -> list[str]:
    if named := os.environ.get("LYNX_MCP_PLAYER"):
        if os.name == "nt":  # backslashes are part of the path there
            return [part.strip('"') for part in shlex.split(named, posix=False)]
        return shlex.split(named)
    if sys.platform == "darwin":
        return ["afplay"]
    if os.name == "nt":
        return [sys.executable, "-c", "import sys, winsound; winsound.PlaySound(sys.argv[1], winsound.SND_FILENAME)"]
    for player in (["pw-play"], ["paplay"], ["aplay", "-q"], ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]):
        if shutil.which(player[0]):
            return player
    raise ValueError("No audio player was found; name one with LYNX_MCP_PLAYER")


def _hush() -> bool:
    process, file = _player["process"], _player["file"]
    playing = process is not None and process.poll() is None
    if playing:
        process.terminate()
        process.wait(5)
    if file is not None:
        Path(file).unlink(missing_ok=True)
    _player.update(process=None, file=None)
    return playing


atexit.register(_hush)


@tool()
def preview(start: float | None = None, end: float | None = None, tracks: list[Ref] | None = None, pattern: Ref | None = None) -> dict:
    """Play part of the song (or a pattern) to the user once, from start to end in beats, without touching LYNX's transport.

    tracks lets them hear only some mixer tracks together, before the Master's effects. It returns while the sound plays;
    stop_preview ends it early. The user hears it; you do not, so measure it if you need to know how it sounds.
    """
    document, index = _open(pattern)
    if tracks:
        chosen = list(dict.fromkeys(mixer_index(t, document) for t in tracks))
        limit(len(chosen), 1, 16, "The number of tracks")
        with ThreadPoolExecutor(PARALLEL) as pool:
            takes = list(pool.map(lambda n: _try_capture(document, index, n), chosen))
        heard = [t for t in takes if t is not None]
        if not heard:
            raise ValueError("Those tracks are silent here")
        rate, length = heard[0][1], max(len(s) for s, _ in heard)
        sound = sum(np.pad(s, ((0, length - len(s)), (0, 0))) for s, _ in heard)
    else:
        sound, rate = _capture(document, index)
    sound = np.array(_part(sound, rate, document, start, end))
    fade = min(len(sound) // 2, round(rate * 0.005))  # a cut in the middle of a wave would click
    if fade and start:
        sound[:fade] *= np.linspace(0, 1, fade)[:, None]
    if fade and end is not None:
        sound[-fade:] *= np.linspace(1, 0, fade)[:, None]
    peak = float(np.max(np.abs(sound), initial=0.0))
    if peak < 1e-4:
        raise ValueError("That part is silent")
    command = _player_command()
    handle, name = tempfile.mkstemp(prefix="lynx-preview-", suffix=".wav")
    os.close(handle)
    audio.write_wav(name, sound / max(1.0, peak), rate)
    with _player_lock:
        _hush()
        try:
            process = subprocess.Popen([*command, name], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as error:
            Path(name).unlink(missing_ok=True)
            raise ValueError(f"The audio player did not start: {error}") from None
        _player.update(process=process, file=name)
    return {"playing": True, "seconds": round(len(sound) / rate, 2),
            **({"turned_down_db": round(20 * float(np.log10(peak)), 2)} if peak > 1 else {})}


def _try_capture(document: dict, pattern: int | None, insert: int) -> tuple[np.ndarray, int] | None:
    try:
        return _capture(document, pattern, insert)
    except SilentRender:
        return None


@tool()
def stop_preview() -> dict:
    """Stop the sound that preview is playing."""
    with _player_lock:
        return {"was_playing": _hush()}
