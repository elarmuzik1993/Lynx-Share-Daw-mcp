"""Headless rendering: a copy of the open project goes to a second, windowless LYNX that exports it.

The copy lives in a private temporary folder with a throwaway LYNX profile, so neither the open project nor
the user's settings are touched. Only the plugin list is copied, so hosted plugins load.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .client import LynxError, settings_dir


class SilentRender(LynxError):
    """LYNX treats an export that peaks below -60 dBFS as a failure; for measuring, silence is an answer."""


FORMATS = {".wav", ".flac", ".ogg", ".mp3", ".aiff", ".m4a"}
PROJECTS = {".flp": "--export-flp", ".dawproject": "--export-dawproject", ".flm": "--export-flm"}


def lynx_binary() -> Path:
    candidates = [os.environ.get("LYNX_BIN")]
    if sys.platform == "darwin":
        candidates += ["/Applications/LYNX.app/Contents/MacOS/LYNX",
                       str(Path.home() / "Applications/LYNX.app/Contents/MacOS/LYNX")]
    elif os.name == "nt":
        candidates.append(str(Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "LYNX/LYNX.exe"))
    candidates += [shutil.which("LYNX"), shutil.which("lynx-share")]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    raise LynxError("The LYNX program was not found. Set LYNX_BIN to its full path.")


def allowed(path: str, *, exists: bool = False) -> Path:
    """An absolute path, inside LYNX_MCP_ALLOWED_PATHS when that is set."""
    result = Path(path).expanduser()
    if not result.is_absolute():
        raise ValueError(f"Give a full path, not '{path}'")
    result = result.resolve()
    limits = [Path(p).expanduser().resolve() for p in os.environ.get("LYNX_MCP_ALLOWED_PATHS", "").split(os.pathsep) if p]
    if limits and not any(result.is_relative_to(limit) for limit in limits):
        raise ValueError(f"{result} is outside the folders this server may use")
    if exists and not result.is_file():
        raise ValueError(f"There is no file at {result}")
    return result


def output_path(path: str, overwrite: bool, suffixes: set[str]) -> Path:
    result = allowed(path)
    if result.suffix.lower() not in suffixes:
        raise ValueError(f"The file name must end in one of: {', '.join(sorted(suffixes))}")
    if not result.parent.is_dir():
        raise ValueError(f"The folder {result.parent} does not exist")
    if result.exists() and not overwrite:
        raise ValueError(f"{result} already exists; pass overwrite=true to replace it")
    return result


@contextlib.contextmanager
def workspace(document: dict):
    """A private folder holding the project copy and a throwaway profile."""
    with tempfile.TemporaryDirectory(prefix="lynx-mcp-") as name:
        folder = Path(name)
        profile = folder / "profile"
        (profile / "LYNX").mkdir(parents=True)
        for item in ("plugins.xml", "plugin-database.txt", "plugin-names.txt"):
            source = settings_dir() / item
            if source.is_file():
                shutil.copy2(source, profile / "LYNX" / item)
        project = folder / "project.lynx"
        project.write_text(json.dumps(document), encoding="utf-8")
        yield folder, project, {**os.environ, "LYNX_PROFILE_DIR": str(profile), "LYNX_CONTROL_ENABLED": "0"}


def run(arguments: list[str], env: dict, produced: Path) -> None:
    limit = float(os.environ.get("LYNX_MCP_RENDER_TIMEOUT", "600"))
    try:
        done = subprocess.run([str(lynx_binary()), *arguments], env=env, capture_output=True, text=True,
                              errors="replace", timeout=limit, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise LynxError(f"The export did not finish in {limit:.0f} seconds (LYNX_MCP_RENDER_TIMEOUT)") from None
    # A failed export can still leave a file behind, so the exit code decides, not the file.
    if done.returncode != 0 or not produced.exists():
        lines = [line for line in (done.stdout + "\n" + done.stderr).splitlines() if line.strip()]
        reason = lines[-1].split("could not be exported: ")[-1].split(" (report:")[0] if lines else f"exit code {done.returncode}"
        kind = SilentRender if reason.startswith("the render is silent") else LynxError
        raise kind(f"LYNX could not export this: {reason}")


def feeding(mixer: list[dict], insert: int) -> set[int]:
    """The mixer tracks heard through `insert`, itself included."""
    group, waiting = {insert}, [insert]
    while waiting:
        target = waiting.pop()
        for i, track in enumerate(mixer):
            if i and i not in group and any(s[0] == target for s in track.get("sends", [])):
                group.add(i)
                waiting.append(i)
    return group


def isolate(mixer: list[dict], insert: int) -> list[dict]:
    """The mixer with every track that feeds `insert` cut off from anywhere else.

    LYNX's own single-track export leaves those tracks routed to the Master too, so a reverb track would come out with
    the dry sound in it, and a ducked track with its sidechain trigger.
    """
    group = feeding(mixer, insert)
    result = list(mixer)
    for i in group - {insert}:
        kept = [s for s in mixer[i].get("sends", []) if s[0] in group]
        result[i] = {**mixer[i], "toMaster": False, "sends": kept,
                     "preSends": [t for t in mixer[i].get("preSends", []) if t in group]}
    return result


def render(document: dict, target: Path, *, pattern: int | None = None, insert: int = 0,
           options: tuple[str, ...] = ()) -> None:
    """Export a song, one pattern, or one mixer track's own output to an audio file."""
    document = dict(document)
    arguments = []
    if pattern is not None:
        document["currentPattern"] = pattern
        arguments.append("--pattern")
    elif not document.get("playlist"):
        raise LynxError("The Playlist is empty, so there is no song to render. Place patterns first, or render one pattern.")
    if insert:
        document["mixer"] = isolate(document["mixer"], insert)
        arguments += ["--insert", str(insert)]
    with workspace(document) as (folder, project, env):
        made = folder / f"out{target.suffix.lower()}"
        run(["--export", str(project), str(made), *arguments, *options], env, made)
        shutil.move(made, target)


# What LYNX writes beside an exported project. The project refers to these by full path.
COMPANIONS = {".flp": " audio", ".flm": " Samples"}


def companion(target: Path) -> Path | None:
    ending = COMPANIONS.get(target.suffix.lower())
    return target.with_name(target.stem + ending) if ending else None


def convert(document: dict, target: Path) -> str:
    """Write the project in another program's format and return LYNX's report on what became of each part.

    LYNX writes straight to the target, never to a temporary folder: the project holds the full paths of the audio
    beside it, so moving it afterwards would leave its clips empty. A failed export puts the previous file back.
    """
    report = target.with_name(target.name + ".txt")
    keep_report = report.exists()
    with workspace(document) as (folder, project, env):
        previous = folder / "previous"
        if target.exists():
            shutil.move(target, previous)
        try:
            run([PROJECTS[target.suffix.lower()], str(project), str(target)], env, target)
        except BaseException:
            target.unlink(missing_ok=True)
            if previous.exists():
                shutil.move(previous, target)
            raise
        finally:
            text = report.read_text(encoding="utf-8", errors="replace") if report.exists() else ""
            if not keep_report:
                report.unlink(missing_ok=True)
    return text
