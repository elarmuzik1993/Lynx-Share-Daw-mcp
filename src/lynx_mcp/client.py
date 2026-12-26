"""Client for LYNX SHARE's Remote Control API (protocol lynx-control/1).

Every request is its own authenticated loopback connection. Writes carry the project identity and
revision they were planned on. LYNX refuses a stale write before changing anything, so that one case is
retried here from a fresh read. A write whose reply was lost is never repeated.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import os
import secrets
import socket
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

PROTOCOL = "lynx-control/1"
MAX_FRAME = 1024 * 1024
MAX_PATCH_OPS = 128
RETRIES = 4
# LYNX 0.1.35 saves these for some songs, but its Remote API does not know them and then refuses every document edit.
# Both only time automation: without them, LYNX uses its own timing instead of FL Studio's.
BLOCKING_FIELDS = {"flAutomationPpq": "written for a project imported from FL Studio",
                   "tempoRev": "written for a song whose tempo is automated"}


class LynxError(Exception):
    def __init__(self, message: str, code: str = "failed", uncertain: bool = False):
        super().__init__(message)
        self.code = code
        self.uncertain = uncertain


def settings_dir() -> Path:
    if os.environ.get("LYNX_PROFILE_DIR"):
        return Path(os.environ["LYNX_PROFILE_DIR"]) / "LYNX"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", str(Path.home()))) / "LYNX"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/LYNX"
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config / "LYNX"


def discovery_path() -> Path:
    if os.environ.get("LYNX_CONTROL_DISCOVERY"):
        return Path(os.environ["LYNX_CONTROL_DISCOVERY"])
    return settings_dir() / "control/connection.json"


def _is_hex(value: Any, size: int) -> bool:
    return isinstance(value, str) and len(value) == size and all(c in "0123456789abcdef" for c in value)


def _titled_effects(document: dict, patch: list[dict]) -> list[str]:
    """The effects with a title of their own that a patch changes."""
    paths = [str(step.get("path", "")) + "/" for step in patch if isinstance(step, dict) and step.get("op") != "test"]
    found = []
    for i, track in enumerate(document.get("mixer", [])):
        for slot, effect in enumerate(track.get("effects", [])):
            here = f"/mixer/{i}/effects/{slot}/"
            if "title" in effect and any(path.startswith(here) or here.startswith(path) for path in paths):
                found.append(f"'{effect['title']}' (track '{track['name']}', slot {slot})")
    return found


def explain_refusal(error: LynxError, document: dict, patch: list[dict]) -> LynxError:
    """Say which field makes LYNX refuse an edit, when it is one that LYNX itself wrote."""
    if "editable document allowlist" not in str(error):
        return error
    found = [f"'{name}' ({why})" for name, why in BLOCKING_FIELDS.items() if name in document]
    if not found:
        if titled := _titled_effects(document, patch):
            return LynxError(
                f"LYNX refuses this edit because it changes an effect that has a title of its own: {', '.join(titled)}. LYNX's Remote "
                "API does not support the 'title' field. Trying again will not help. set_parameters still works on the effect, and "
                "other effects can be edited; the user makes this change in LYNX.", "blocked")
        return error
    return LynxError(
        f"LYNX refuses this kind of edit for the whole project, because the project holds {' and '.join(found)}, which LYNX's "
        "Remote API does not support. Trying again will not help. These still work: tempo, volume, pan, mute, solo, notes, patterns, "
        "Playlist clips, adding instruments and effects, and plugin parameters. To lift the limit, call save_project_copy with "
        "editable=true and ask the user to open that copy; otherwise the user makes this change in LYNX.", "blocked")


class Client:
    def __init__(self) -> None:
        # LYNX keeps four project snapshots and drops them all at an edit, so tools running side by side take turns.
        self._turn = threading.RLock()

    def record(self) -> dict:
        """Read the private discovery record. Read per request, because LYNX rotates it at every start."""
        path = discovery_path()
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, flags)
        except FileNotFoundError:
            raise LynxError(
                "LYNX is not reachable. Open LYNX and turn on Settings > General > 'Let other apps on this PC "
                "control LYNX (Remote API)', or start it with the launch_lynx tool.", "offline") from None
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if os.name != "nt" and (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077):
                raise LynxError("LYNX's connection record is not private to this user; refusing to use it")
            data = json.loads(handle.read(16385))
        if data.get("protocol") != PROTOCOL or data.get("host") != "127.0.0.1":
            raise LynxError("This LYNX speaks an unsupported remote-control protocol")
        if type(data.get("port")) is not int or not _is_hex(data.get("token"), 64):
            raise LynxError("LYNX's connection record is malformed")
        return data

    def call(self, op: str, args: dict | None = None, *, write: bool = False, timeout: float = 75) -> dict:
        record = self.record()
        key = record["token"].encode("ascii")
        nonce = secrets.token_hex(16)

        def proof(role: str, server: str) -> str:
            return hmac.new(key, f"{PROTOCOL}\n{role}\n{nonce}\n{server}".encode("ascii"), hashlib.sha256).hexdigest()

        def encode(value: dict) -> bytes:
            return json.dumps(value, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"

        def receive(stream, limit: int) -> dict:
            line = stream.readline(limit + 2)
            if not line.endswith(b"\n"):
                raise LynxError("LYNX closed the connection early")
            value = json.loads(line)
            if not isinstance(value, dict):
                raise LynxError("LYNX sent an unexpected reply")
            return value

        request = encode({"op": op, "args": args or {}})
        if len(request) > MAX_FRAME:
            raise LynxError("This edit is too large for one request; split it into smaller parts", "limit")
        try:
            connection = socket.create_connection(("127.0.0.1", record["port"]), timeout=3)
        except OSError:
            raise LynxError("LYNX is not answering. It may have been closed, or its Remote API turned off.", "offline") from None
        with connection, connection.makefile("rb") as stream:
            connection.sendall(encode({"type": "hello", "protocol": PROTOCOL, "nonce": nonce}))
            challenge = receive(stream, 1024)
            server = challenge.get("nonce")
            # The server proves itself first, so nothing is sent to another program that took the port.
            if not _is_hex(server, 32) or not hmac.compare_digest(str(challenge.get("proof")), proof("server", server)):
                raise LynxError("The program on LYNX's port could not prove it is LYNX")
            connection.sendall(encode({"type": "auth", "proof": proof("client", server)}))
            if receive(stream, 1024).get("type") != "ready":
                raise LynxError("LYNX refused this client")
            connection.settimeout(timeout)
            try:
                connection.sendall(request)
                reply = receive(stream, MAX_FRAME)
            except (OSError, ValueError, LynxError) as error:
                if write:
                    raise LynxError(f"The connection dropped during {op}. The edit may or may not have been applied: "
                                    "check the project before trying again.", "uncertain", True) from error
                raise LynxError(f"No reply from LYNX to {op}: {error}") from error
        if reply.get("ok") is not True:
            message = str(reply.get("error", "LYNX refused the request")).replace(record["token"], "***")
            if message.startswith("Stop playback"):
                message += " (call the stop tool first)"
            raise LynxError(message, str(reply.get("code", "failed")), reply.get("uncertain") is True)
        return reply["result"]

    # --- guarded writes -----------------------------------------------------------------------------------------

    @staticmethod
    def fence(observed: dict) -> dict:
        return {"expectedProjectId": observed["projectId"], "expectedEpoch": observed["controlEpoch"],
                "expectedRevision": observed["revision"]}

    def transact(self, plan: Callable[[], tuple[str, dict, Any]]) -> tuple[dict, Any]:
        """Run plan() (read, then return op, args, extra) and send it; plan again if the project moved meanwhile."""
        for attempt in range(RETRIES):
            try:
                with self._turn:
                    op, args, extra = plan()
                    return self.call(op, args, write=True), extra
            except LynxError as error:
                if error.code != "changed" or error.uncertain or attempt == RETRIES - 1:
                    raise
            time.sleep(0.1 * (attempt + 1))
        raise AssertionError("unreachable")

    def write(self, op: str, args: dict) -> dict:
        def plan():
            return op, {**args, **self.fence(self.call("status"))}, None
        return self.transact(plan)[0]

    # --- whole project ------------------------------------------------------------------------------------------

    def read_document(self) -> tuple[dict, dict]:
        for attempt in range(RETRIES):
            try:
                with self._turn:
                    return self._read_document()
            except LynxError as error:
                if error.code != "changed" or attempt == RETRIES - 1:
                    raise
            time.sleep(0.1 * (attempt + 1))  # another program may be reading or editing too
        raise AssertionError("unreachable")

    def _read_document(self) -> tuple[dict, dict]:
        page = self.call("project.read", {"limit": 65536})
        first, data = page, bytearray(base64.b64decode(page["data"]))
        while "nextOffset" in page:
            page = self.call("project.read", {"snapshotId": first["snapshotId"], "offset": len(data), "limit": 65536,
                                              "expectedDocumentHash": first["documentHash"]})
            data += base64.b64decode(page["data"])
        if len(data) != first["totalBytes"] or hashlib.sha256(data).hexdigest() != first["documentHash"]:
            raise LynxError("The project copy LYNX sent is incomplete")
        return json.loads(data), first

    def edit_document(self, change: Callable[[dict], Any]) -> Any:
        """Let change(document) edit a copy, then commit the difference as one undo step."""
        document: dict = {}
        patch: list[dict] = []

        def plan():
            nonlocal document, patch
            document, seen = self.read_document()
            edited = copy.deepcopy(document)
            extra = change(edited)
            patch = make_patch(document, edited)
            if not patch:
                raise _NoChange(extra)
            return "project.edit", {**self.fence(seen), "snapshotId": seen["snapshotId"],
                                    "expectedDocumentHash": seen["documentHash"], "patch": patch}, extra
        try:
            return self.transact(plan)[1]
        except _NoChange as unchanged:
            return unchanged.extra
        except LynxError as error:
            raise explain_refusal(error, document, patch) from error

    def patch_document(self, patch: list[dict]) -> dict:
        """Send the caller's own JSON Patch once, planned on the project as it is now."""
        with self._turn:
            document, seen = self.read_document()
            try:
                return self.call("project.edit", {**self.fence(seen), "snapshotId": seen["snapshotId"],
                                                  "expectedDocumentHash": seen["documentHash"], "patch": patch}, write=True)
            except LynxError as error:
                raise explain_refusal(error, document, patch) from error

    # --- notes --------------------------------------------------------------------------------------------------

    def read_notes(self, pattern: int) -> tuple[list[dict], dict]:
        for _ in range(RETRIES):
            page = first = self.call("pattern.notes", {"index": pattern})
            notes = list(page["notes"])
            while "nextOffset" in page and page["revision"] == first["revision"]:
                page = self.call("pattern.notes", {"index": pattern, "offset": page["nextOffset"]})
                notes += page["notes"]
            if page["revision"] == first["revision"] and len(notes) == first["totalNotes"]:
                return notes, first
        raise LynxError("The pattern kept changing while it was read; try again", "changed")

    def edit_notes(self, pattern: int, change: Callable[[list[dict]], tuple[list[dict], Any]]) -> Any:
        def plan():
            notes, seen = self.read_notes(pattern)
            edited, extra = change(copy.deepcopy(notes))
            return "pattern.replace_notes", {**self.fence(seen), "index": pattern, "notes": edited}, extra
        return self.transact(plan)[1]


class _NoChange(Exception):
    def __init__(self, extra: Any):
        self.extra = extra


def _pointer(parts: tuple) -> str:
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def _same(a: Any, b: Any) -> bool:
    """Equality that tells true from 1, which Python's == does not."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(_same, a, b))
    return a == b


def _diff(old: Any, new: Any, path: tuple, depth: int) -> list[dict]:
    if _same(old, new):
        return []
    if depth > 0 and isinstance(old, dict) and isinstance(new, dict):
        ops = [{"op": "remove", "path": _pointer(path + (k,))} for k in old if k not in new]
        for key, value in new.items():
            if key not in old:
                ops.append({"op": "add", "path": _pointer(path + (key,)), "value": value})
            else:
                ops += _diff(old[key], value, path + (key,), depth - 1)
        return ops
    if depth > 0 and isinstance(old, list) and isinstance(new, list):
        shared = min(len(old), len(new))
        ops = [op for i in range(shared) for op in _diff(old[i], new[i], path + (i,), depth - 1)]
        ops += [{"op": "remove", "path": _pointer(path + (i,))} for i in range(len(old) - 1, shared - 1, -1)]
        ops += [{"op": "add", "path": _pointer(path + ("-",)), "value": value} for value in new[shared:]]
        return ops
    return [{"op": "replace", "path": _pointer(path), "value": new}]


def make_patch(old: dict, new: dict) -> list[dict]:
    """The finest JSON Patch that fits LYNX's limit of 128 operations."""
    for depth in (12, 5, 4, 3, 2, 1):
        patch = _diff(old, new, (), depth)
        if len(patch) <= MAX_PATCH_OPS:
            return patch
    raise LynxError("This edit touches too many parts of the project; split it up", "limit")
