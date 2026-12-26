"""The Playlist: clips, tracks, markers, sections and the loop."""
from __future__ import annotations

from typing import Literal

from . import music
from .core import Ref, channel_index, find, given, limit, lynx, pattern_index, session, tool


def _playlist() -> dict:
    clips, first = [], None
    while True:
        page = lynx.call("playlist.inspect", {"offset": len(clips), "limit": 1000})
        first = first or page
        clips += page["clips"]
        if not page["hasMore"]:
            return {**first, "clips": clips}


def _edit(edits: list[dict]) -> dict:
    if len(edits) > 128:
        raise ValueError(f"That is {len(edits)} clip edits; the limit is 128 at a time")
    result = lynx.write("playlist.edit", {"edits": edits})
    return {"created": result["createdClipIds"], "updated": result["updated"], "removed": result["removed"],
            "clips_in_playlist": result["totalClips"]}


@tool(reads=True)
def get_playlist(track: int | None = None, start: float = 0, end: float | None = None) -> dict:
    """The arrangement: clips with their ids, playlist tracks, markers, sections and loop. Positions in beats."""
    state = _playlist()
    names = {"pattern": state["patterns"], "automation": state["automations"]}
    audio = {c["index"]: c["name"] for c in state["audioChannels"]}
    clips = []
    for c in state["clips"]:
        if (track is not None and c["track"] != track) or c["start"] + c["length"] <= music.ticks(start) \
                or (end is not None and c["start"] >= music.ticks(end)):
            continue
        source = audio.get(c["channel"]) if c["kind"] == "audio" else names[c["kind"]][c[c["kind"]]]["name"]
        clips.append({"clip_id": c["clipId"], "kind": c["kind"], "source": source, "track": c["track"], "start": music.beats(c["start"]),
                      "length": music.beats(c["length"]), "offset": music.beats(c["offset"]), "muted": c["muted"],
                      **({"gain_db": music.to_db(c["gain"]), "fade_in": music.beats(c["fadeIn"]), "fade_out": music.beats(c["fadeOut"]),
                          "pitch": c["pitch"]} if c["kind"] == "audio" else {})})
    document, _ = lynx.read_document()
    place = _arrangement(document)
    return {"clips": clips, "tracks": [{"index": t["index"], "name": t["name"], "muted": t["muted"]} for t in state["tracks"]
                                       if t["name"] or t["muted"]],
            "markers": [_marker(m) for m in place.get("markers", [])],
            "sections": [{"name": s[2], "start": music.beats(s[0]), "length": music.beats(s[1])} for s in place.get("sections", [])],
            "loop": [music.beats(t) for t in document["loop"]] if "loop" in document else None}


@tool()
def place_pattern(pattern: Ref, start: float, track: int = 0, times: int = 1, length: float | None = None) -> dict:
    """Put a pattern in the Playlist at a beat, repeated end to end. length (beats) cuts or extends each clip."""
    limit(times, 1, 128, "times")
    state = session()
    index = pattern_index(pattern, state)
    size = music.ticks(length) if length is not None else state["patterns"][index]["effectiveLengthTicks"]
    if size <= 0:
        raise ValueError("The pattern is empty; write its notes first or give length")
    return _edit([{"action": "add", "kind": "pattern", "pattern": index, "track": track, "start": music.ticks(start) + i * size,
                   "length": size} for i in range(times)])


@tool()
def arrange_song(sections: list[dict], start: float = 0) -> dict:
    """Lay out a whole song in one undo step. Each section: {"name": "Verse", "bars": 8, "patterns": ["Drums", "Bass"]}.

    Every pattern gets its own playlist track and loops to fill the section. Then names the sections (a second step).
    """
    state = session()
    bar, at, edits, lanes, named = state["barTicks"], music.ticks(start), [], {}, []
    for section in sections:
        if not isinstance(section.get("bars"), (int, float)) or section["bars"] <= 0:
            raise ValueError('Each section needs "bars" above 0')
        end = at + round(section["bars"] * bar)
        for ref in section.get("patterns", []):
            index = pattern_index(ref, state)
            size = state["patterns"][index]["effectiveLengthTicks"]
            if size <= 0:
                raise ValueError(f"Pattern '{ref}' is empty")
            track = lanes.setdefault(index, len(lanes))
            for position in range(at, end, size):
                edits.append({"action": "add", "kind": "pattern", "pattern": index, "track": track, "start": position,
                              "length": min(size, end - position)})
        named.append((at, end - at, str(section.get("name", ""))))
        at = end
    if not edits:
        raise ValueError("No section names a pattern")
    result = _edit(edits)
    if any(name for _, _, name in named):
        def change(d: dict) -> None:
            _arrangement(d, create=True).setdefault("sections", []).extend([a, n, name, 0, 0] for a, n, name in named)
        try:
            _set_sections(change)
        except Exception as error:  # the clips are in place; report rather than fail the whole call
            result["sections_not_named"] = str(error)
    return {**result, "tracks": {state["patterns"][i]["name"]: lane for i, lane in lanes.items()}, "ends_at_beat": music.beats(at)}


@tool()
def place_automation(automation: Ref, start: float, track: int, length: float | None = None) -> dict:
    """Put an automation clip in the Playlist; it acts only where it is placed."""
    state = _playlist()
    index = find(state["automations"], automation, "automation")
    size = music.ticks(length) if length is not None else state["automations"][index]["length"]
    return _edit([{"action": "add", "kind": "automation", "automation": index, "track": track, "start": music.ticks(start), "length": max(1, size)}])


@tool()
def place_audio(channel: Ref, start: float, length: float, track: int = 0) -> dict:
    """Put a copy of an audio clip channel in the Playlist. New audio files have to be dragged into LYNX by the user first."""
    state = session()
    index = channel_index(channel, state)
    if state["channels"][index]["instrument"] != "audioClip":
        raise ValueError(f"'{state['channels'][index]['name']}' is not an audio clip channel")
    return _edit([{"action": "add", "kind": "audio", "channel": index, "track": track, "start": music.ticks(start), "length": music.ticks(length)}])


@tool()
def edit_clips(clip_ids: list[str], start: float | None = None, move_beats: float | None = None, track: int | None = None,
               length: float | None = None, offset: float | None = None, muted: bool | None = None, gain_db: float | None = None,
               pan: float | None = None, pitch: float | None = None, fade_in: float | None = None, fade_out: float | None = None,
               reversed: bool | None = None) -> dict:
    """Move, trim, mute or shape Playlist clips. Gain, pan, pitch, fades and reversing are for audio clips. Times in beats."""
    if start is not None and move_beats is not None:
        raise ValueError("Give start or move_beats, not both")
    known = {c["clipId"]: c for c in _playlist()["clips"]}
    common = given(track=track, muted=muted, pan=pan, pitch=pitch, reversed=reversed,
                   length=None if length is None else music.ticks(length), offset=None if offset is None else music.ticks(offset),
                   fadeIn=None if fade_in is None else music.ticks(fade_in), fadeOut=None if fade_out is None else music.ticks(fade_out),
                   gain=None if gain_db is None else music.from_db(gain_db))
    edits = []
    for clip in clip_ids:
        if clip not in known:
            raise ValueError(f"There is no clip {clip}")
        place = music.ticks(start) if start is not None else None if move_beats is None else known[clip]["start"] + music.ticks(move_beats)
        edits.append({"action": "update", "clipId": clip, **common, **given(start=place)})
    if not common and start is None and move_beats is None:
        raise ValueError("Give at least one thing to change")
    return _edit(edits)


@tool()
def duplicate_clips(clip_ids: list[str], offset_beats: float, times: int = 1) -> dict:
    """Copy clips further along the Playlist, offset_beats later each time, e.g. to repeat a section."""
    limit(times, 1, 64, "times")
    known = {c["clipId"]: c for c in _playlist()["clips"]}
    if missing := [c for c in clip_ids if c not in known]:
        raise ValueError(f"There is no clip {missing[0]}")
    return _edit([{"action": "duplicate", "clipId": c, "start": known[c]["start"] + music.ticks(offset_beats) * turn}
                  for turn in range(1, times + 1) for c in clip_ids])


@tool(destructive=True)
def remove_clips(clip_ids: list[str]) -> dict:
    """Take clips out of the Playlist. Their patterns, audio and automations stay in the project."""
    return _edit([{"action": "remove", "clipId": c} for c in clip_ids])


@tool()
def set_playlist_track(track: int, name: str | None = None, muted: bool | None = None) -> dict:
    """Name or mute a Playlist track."""
    limit(track, 0, 499, "track")
    if name is None and muted is None:
        raise ValueError("Give a name or muted")

    def change(d: dict) -> dict:
        rows = {row[0]: row for row in d.get("playlistTracks", [])}
        old = rows.get(track, [track, "", False])
        rows[track] = [track, old[1] if name is None else name, old[2] if muted is None else muted]
        kept = [rows[i] for i in sorted(rows) if rows[i][1] or rows[i][2]]
        d.pop("playlistTracks", None)
        if kept:
            d["playlistTracks"] = kept
        return {"track": track, "name": rows[track][1], "muted": rows[track][2]}
    return lynx.edit_document(change)


# --- markers, sections, loop ------------------------------------------------------------------------------------

def _arrangement(document: dict, create: bool = False) -> dict:
    """The current arrangement's own data. LYNX leaves it out of a project with one arrangement and no markers."""
    current = document.get("currentArrangement", 0)
    if "arrangements" not in document:
        if not create:
            return {}
        document["arrangements"], document["currentArrangement"] = [{"name": "Arrangement"}], 0
    return document["arrangements"][current]


def _tidy(document: dict) -> None:
    """Drop an arrangement list that holds nothing, as LYNX itself does when it saves."""
    places = document.get("arrangements", [])
    if len(places) == 1 and not any(places[0].get(k) for k in ("markers", "sections", "chords", "blocks")):
        document.pop("arrangements")
        document.pop("currentArrangement", None)


def _marker(m: list) -> dict:
    return {"beat": music.beats(m[0]), "name": m[1], **({"time_signature": f"{m[2]}/{m[3]}"} if m[2] else {})}


@tool()
def add_marker(beat: float, name: str, time_signature: str | None = None) -> dict:
    """Add a marker to the Playlist's ruler. time_signature, e.g. "3/4", changes the meter from there."""
    top, bottom = (int(x) for x in time_signature.split("/")) if time_signature else (0, 4)

    def change(d: dict) -> dict:
        place = _arrangement(d, create=True)
        if place.get("markerNotes") or place.get("markerKeys"):
            raise ValueError("This arrangement's markers carry notes or keys that refer to their order; add the marker in LYNX")
        entry = [music.ticks(beat), name, top, bottom] + ([8] if time_signature else [])
        place["markers"] = sorted([*place.get("markers", []), entry], key=lambda m: m[0])
        return {"markers": [_marker(m) for m in place["markers"]]}
    return lynx.edit_document(change)


@tool(destructive=True)
def remove_marker(name: str | None = None, beat: float | None = None) -> dict:
    """Remove Playlist markers by name or position."""
    if name is None and beat is None:
        raise ValueError("Give the marker's name or beat")

    def change(d: dict) -> dict:
        place = _arrangement(d)
        if place.get("markerNotes") or place.get("markerKeys"):
            raise ValueError("This arrangement's markers carry notes or keys that refer to their order; remove the marker in LYNX")
        kept = [m for m in place.get("markers", []) if not ((name is None or m[1] == name) and (beat is None or m[0] == music.ticks(beat)))]
        removed = len(place.get("markers", [])) - len(kept)
        if not removed:
            raise ValueError("No marker matches")
        place.pop("markers")
        if kept:
            place["markers"] = kept
        _tidy(d)
        return {"removed": removed, "markers": [_marker(m) for m in kept]}
    return lynx.edit_document(change)


@tool()
def set_sections(sections: list[dict]) -> dict:
    """Replace the song's named sections, e.g. [{"name": "Verse", "start": 0, "length": 32}] in beats. [] clears them."""
    rows = [[music.ticks(s["start"]), music.ticks(s["length"]), str(s["name"]), 0, 0] for s in sections]

    def change(d: dict) -> None:
        place = _arrangement(d, create=True)
        place.pop("sections", None)
        if rows:
            place["sections"] = rows
        _tidy(d)
    _set_sections(change)
    return {"sections": [{"name": r[2], "start": music.beats(r[0]), "length": music.beats(r[1])} for r in rows]}


def _set_sections(change) -> None:
    def numbered(d: dict) -> None:
        change(d)
        used = {s[4] for a in d.get("arrangements", []) for s in a.get("sections", [])}
        following = max(used | {0}) + 1
        for a in d.get("arrangements", []):
            if a.get("sections"):
                a["sections"].sort(key=lambda s: s[0])
                for s in a["sections"]:
                    if s[4] == 0:
                        s[4], following = following, following + 1
    lynx.edit_document(numbered)


@tool()
def set_loop(start: float | None = None, end: float | None = None, mode: Literal["set", "clear"] = "set") -> dict:
    """Set the Playlist's loop range in beats, or clear it."""
    if mode == "set" and (start is None or end is None or end <= start or start < 0):
        raise ValueError("Give a start and a later end")

    def change(d: dict) -> None:
        if mode == "clear":
            d.pop("loop", None)
        else:
            d["loop"] = [music.ticks(start), music.ticks(end)]
    lynx.edit_document(change)
    return {"loop": None if mode == "clear" else [start, end]}
