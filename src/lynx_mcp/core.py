"""What the tool modules share: the server object, the client, and finding things by name."""
from __future__ import annotations

import functools
import inspect
from typing import Any, Callable

import anyio.to_thread
import pydantic_core
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from .client import Client, LynxError

INSTRUCTIONS = """\
Controls the project open in the LYNX SHARE DAW.

Start with get_project. Refer to channels, patterns, mixer tracks and automations by name or index (0-based).
Positions and lengths are in beats (quarter notes) from 0; bar 1 starts at beat 0. Levels are in dB.

How a LYNX song fits together: a channel is one instrument in the Channel Rack and plays through one mixer
track; a pattern holds notes for any number of channels; the Playlist places patterns (and audio and automation)
on the song's timeline. Mixer track 0 is the Master. Notes in a pattern are not in the song until
place_pattern puts the pattern in the Playlist.

LYNX accepts edits only while playback is stopped (call stop). Each edit is one undo step in LYNX, except where a tool says it makes two.
The user saves the project in LYNX; save_project_copy writes a separate copy.
preview plays part of the song to the user. delete_channel and delete_pattern shift later indexes, so prefer names.
Before and after a mix change, use measure_mix or measure_mixer_tracks so that you report what really changed.
"""

mcp = FastMCP("lynx", instructions=INSTRUCTIONS)
lynx = Client()
Ref = int | str


def tool(*, reads: bool = False, destructive: bool = False) -> Callable:
    """Register a tool. It runs in a worker thread, so a long render never blocks the server."""
    def register(function: Callable) -> Callable:
        @functools.wraps(function)
        async def run(*args, **kwargs):
            try:
                result = await anyio.to_thread.run_sync(functools.partial(function, *args, **kwargs))
                # FastMCP would indent it, which makes long answers far longer.
                return pydantic_core.to_json(result, fallback=str).decode()
            except (LynxError, ValueError) as error:
                raise ToolError(str(error)) from error
        run.__signature__ = inspect.signature(function, eval_str=True)
        mcp.add_tool(run, name=function.__name__, description=inspect.getdoc(function),
                     annotations=ToolAnnotations(readOnlyHint=reads, destructiveHint=destructive, openWorldHint=False))
        return function
    return register


def find(items: list[dict], ref: Ref, what: str) -> int:
    """The index of an item given by index or by name (exact, then ignoring case, then a unique part of the name)."""
    if isinstance(ref, str) and not any(item.get("name") == ref for item in items) and ref.strip().isdigit():
        ref = int(ref)
    if isinstance(ref, int):
        if 0 <= ref < len(items):
            return ref
        raise ValueError(f"There is no {what} {ref}; there are {len(items)} (0 to {len(items) - 1})" if items
                         else f"The project has no {what}s")
    wanted = ref.strip().lower()
    names = [str(item.get("name", "")).lower() for item in items]
    for matches in ([i for i, item in enumerate(items) if item.get("name") == ref],
                    [i for i, name in enumerate(names) if name == wanted],
                    [i for i, name in enumerate(names) if wanted and wanted in name]):
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise ValueError(f"Several {what}s match '{ref}' (indexes {matches}); use the index")
    shown = ", ".join(str(item.get("name", "")) for item in items[:40])
    raise ValueError(f"There is no {what} called '{ref}'. There are: {shown}")


def edit_with_controls(change: Callable[[dict], Any], op: str, controls: dict) -> dict:
    """Edit the project in one step. If LYNX refuses all such edits here, still set the controls that have their own request.

    Returns what to add to the tool's answer: nothing, or why the rest was not changed.
    """
    try:
        lynx.edit_document(change)
    except LynxError as error:
        if error.code != "blocked" or not controls:
            raise
        lynx.write(op, controls)
        return {"rest_not_changed": str(error)}
    return {}


def session() -> dict:
    return lynx.call("session.inspect")


def channel_index(ref: Ref, state: dict | None = None) -> int:
    return find((state or session())["channels"], ref, "channel")


def mixer_index(ref: Ref, state: dict | None = None) -> int:
    if isinstance(ref, str) and ref.strip().lower() == "master":
        return 0
    return find((state or session())["mixer"], ref, "mixer track")


def pattern_index(ref: Ref, state: dict | None = None) -> int:
    return find((state or session())["patterns"], ref, "pattern")


def limit(value: float, low: float, high: float, what: str) -> float:
    if not low <= value <= high:
        raise ValueError(f"{what} must be between {low} and {high}, not {value}")
    return value


def colour(value: str) -> str:
    """'#ff8800' as LYNX stores it."""
    text = value.strip().lstrip("#").upper()
    if len(text) != 6 or any(c not in "0123456789ABCDEF" for c in text):
        raise ValueError(f"'{value}' is not a colour such as #FF8800")
    return text


def given(**values: Any) -> dict:
    return {key: value for key, value in values.items() if value is not None}
