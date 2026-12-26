"""Deleting channels and patterns.

Everything in a project refers to channels, patterns and automations by position, and the Remote API leaves it to the
client to renumber them. LYNX checks that no reference dangles, but cannot tell one that points at the wrong neighbour.
So this renumbers what it knows, and refuses a project that holds anything else that could refer to them.
"""
from __future__ import annotations

from .client import LynxError
from .core import Ref, channel_index, lynx, pattern_index, session, tool

PATTERN, AUDIO, AUTOMATION = 0, 1, 2  # kinds of Playlist clips
CHANNEL_TARGETS = {"channelVolume", "channelPan", "channelParam", "channelAdjust"}

# Parts of a project that refer to no channel, pattern or automation, or are renumbered below.
ROOT = {
    "format", "version", "savedBy", "beatsLaw190gx", "warpLaw190ik", "clipNotes190lq", "bpm", "beatsPerBar", "beatUnit", "swing",
    "autoCrossfades", "playTruncatedNotes", "muteRunsEffects", "slideNoteProps", "exportMarkers", "patternClipTakeover", "pluginLevels",
    "mixerLevelPdc190hq", "currentPattern", "channels", "patterns", "sfModBase190he", "playlist", "clipFadesPerClip", "playlistRowHeight",
    "mixer", "mode", "projectId", "nextUid", "arrangementUids", "arrangements", "currentArrangement", "automations", "info", "loop",
    "playlistTracks", "playlistTrackHeights", "playlistTrackColours", "playlistTrackGroups", "playlistTrackNest", "playlistTrackLocks",
    "playlistTrackSoloLocks", "playlistTrackIcons", "playlistTrackSpacers", "playlistTracksPinned", "playlistTracksHidden",
    "playlistTracksFolded", "masterPitch", "createdAt", "workTime",
}
ARRANGEMENT = {"name", "uid", "clips", "markers", "sections", "loop", "chords", "markerNotes", "markerKeys"}
PATTERN_FIELDS = {"name", "uid", "notes", "length", "draftLength", "colour", "loopMode", "loopOn", "loopStarterGenre", "markers",
                  "markerKeys", "channelLoops", "events"}
AUTOMATION_FIELDS = {"name", "uid", "target", "points", "colour", "rackSlot", "range", "muted", "curve", "tempoMarkers"}
# These refer to channels, but never to patterns.
CHANNEL_ONLY = {"midiLinks", "midiNoteLinks", "midiLinkSettings", "remoteMappings", "initialValues", "modulators", "modulators190ox",
                "playlistTrackModes", "vcas", "mixSnapshots", "grooves", "video", "adr"}


def _known(item: dict, fields: set[str], what: str) -> None:
    if unknown := sorted(set(item) - fields):
        raise LynxError(f"{what} uses features this tool does not renumber ({', '.join(unknown)}); delete it in LYNX instead")


def _clip_lists(document: dict) -> list[tuple[dict, str]]:
    return [(document, "playlist")] + [(a, "clips") for a in document.get("arrangements", []) if "clips" in a]


def _drop_clips(document: dict, kind: int, index: int) -> int:
    """Remove the clips of one pattern, audio channel or automation, and renumber the clips of those after it."""
    place, removed = 0 if kind == PATTERN else 6, 0
    for owner, field in _clip_lists(document):
        kept = []
        for clip in owner.get(field, []):
            if clip[5] == kind and clip[place] == index:
                removed += 1
                continue
            if clip[5] == kind and clip[place] > index:
                clip[place] -= 1
            kept.append(clip)
        if field in owner:
            owner[field] = kept
    return removed


def remove_pattern(document: dict, index: int) -> dict:
    _known(document, ROOT | CHANNEL_ONLY, "The project")
    for a in document.get("arrangements", []):
        _known(a, ARRANGEMENT, f"Arrangement '{a.get('name', '')}'")
    if len(document["patterns"]) < 2:
        raise ValueError("A project keeps at least one pattern; empty it with delete_notes instead")
    name = document["patterns"].pop(index)["name"]
    clips = _drop_clips(document, PATTERN, index)
    for channel in document["channels"]:
        if (starter := channel.get("loopStarter")) and starter[0] >= index:
            if starter[0] == index:
                del channel["loopStarter"]
            else:
                starter[0] -= 1
    current = document.get("currentPattern", 0)
    document["currentPattern"] = min(current - (current > index), len(document["patterns"]) - 1)
    return {"deleted": name, "clips_removed": clips, "patterns_left": len(document["patterns"])}


def _remove_automation(document: dict, index: int) -> int:
    slot = document["automations"].pop(index).get("rackSlot")
    if slot is not None:
        for a in document["automations"]:
            if a.get("rackSlot", -1) > slot:
                a["rackSlot"] -= 1
    if not document["automations"]:
        del document["automations"]
    return _drop_clips(document, AUTOMATION, index)


def remove_channel(document: dict, index: int) -> dict:
    _known(document, ROOT, "The project")
    for a in document.get("arrangements", []):
        _known(a, ARRANGEMENT, f"Arrangement '{a.get('name', '')}'")
    for p in document["patterns"]:
        _known(p, PATTERN_FIELDS, f"Pattern '{p['name']}'")
    for a in document.get("automations", []):
        _known(a, AUTOMATION_FIELDS, f"Automation '{a['name']}'")
    if len(document["channels"]) < 2:
        raise ValueError("This is the project's only channel")

    name = document["channels"].pop(index)["name"]
    notes = 0
    for p in document["patterns"]:
        kept = [n for n in p.get("notes", []) if n[2] != index]
        notes += len(p.get("notes", [])) - len(kept)
        for n in kept:
            n[2] -= n[2] > index
        if "notes" in p:
            p["notes"] = kept
        for field, channel_of in (("channelLoops", lambda row: row[0]), ("events", _targeted)):
            if field in p:
                rows = [row for row in p[field] if channel_of(row) != index]
                for row in rows:
                    if (at := channel_of(row)) is not None and at > index:
                        (row if field == "channelLoops" else row["target"])[0 if field == "channelLoops" else 1] -= 1
                p[field] = rows
                if not rows:
                    del p[field]
    clips = _drop_clips(document, AUDIO, index)

    # LYNX itself would leave this channel's automation behind, controlling nothing.
    gone = [i for i, a in enumerate(document.get("automations", [])) if _targeted(a) == index]
    for i in reversed(gone):
        clips += _remove_automation(document, i)
    for a in document.get("automations", []):
        if (at := _targeted(a)) is not None and at > index:
            a["target"][1] -= 1
        if a.get("rackSlot", -1) > index:
            a["rackSlot"] -= 1
    for channel in document["channels"]:
        if children := channel.get("layer", {}).get("children"):
            channel["layer"]["children"] = [c - (c > index) for c in children if c != index]
    return {"deleted": name, "notes_removed": notes, "clips_removed": clips, "automations_removed": len(gone),
            "channels_left": len(document["channels"])}


def _targeted(item: dict) -> int | None:
    """The channel an automation or event lane controls, if it controls one."""
    return item["target"][1] if item["target"][0] in CHANNEL_TARGETS else None


@tool(destructive=True)
def delete_channel(channel: Ref) -> dict:
    """Delete a channel with its notes, audio clips and automation, as one undo step. Later channels move down by one index."""
    state = session()
    index = channel_index(channel, state)
    return _delete("channels", state["channels"][index]["channelId"], remove_channel)


@tool(destructive=True)
def delete_pattern(pattern: Ref) -> dict:
    """Delete a pattern and its Playlist clips, as one undo step. Later patterns move down by one index."""
    state = session()
    index = pattern_index(pattern, state)
    return _delete("patterns", state["patterns"][index]["patternId"], remove_pattern)


def _delete(collection: str, uid: str, remove) -> dict:
    def change(document: dict) -> dict:
        # By identity, so that a retry after the user moved things still deletes the right one.
        found = [i for i, item in enumerate(document[collection]) if item.get("uid") == uid]
        if not found:
            raise LynxError("It is gone already; read the project again")
        return remove(document, found[0])
    return lynx.edit_document(change)
