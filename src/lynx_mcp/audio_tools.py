"""Rendering and measuring. Everything renders a private copy, so the open project never changes."""
from __future__ import annotations

import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

import numpy as np

from . import audio, music
from .core import Ref, limit, lynx, mixer_index, pattern_index, tool
from .render import FORMATS, PROJECTS, SilentRender, allowed, convert, output_path, render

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


@tool()
def export_project(path: str, overwrite: bool = False) -> dict:
    """Write a copy of the project for another program: .flp (FL Studio), .flm (FL Studio Mobile) or .dawproject (Bitwig, Studio One, Cubase)."""
    target = output_path(path, overwrite, set(PROJECTS))
    convert(lynx.read_document()[0], target)
    return {"file": str(target), "bytes": target.stat().st_size}
