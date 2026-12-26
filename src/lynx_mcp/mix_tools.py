"""Mixer, effects, plugin parameters and automation."""
from __future__ import annotations

from typing import Literal

from . import music
from .client import LynxError
from .core import Ref, channel_index, colour, edit_with_controls, find, given, limit, lynx, mixer_index, session, tool
from .project_tools import catalog, choose


def _strip(document: dict, index: int) -> dict:
    """One mixer track as the tools describe it."""
    m = document["mixer"][index]
    names = [t["name"] for t in document["mixer"]]
    pre = set(m.get("preSends", []))
    result = {
        "index": index, "name": m["name"], "volume_db": music.mixer_db(m["volume"]), "pan": round(m["pan"], 3),
        "muted": m["muted"], "solo": m["solo"], "stereo_separation": m.get("stereo", 0.0), "phase_inverted": m.get("invertPhase", False),
        "sends": [{"to": names[t], "index": t, "level_db": music.to_db(level), "pre_fader": t in pre} for t, level in m.get("sends", [])],
        "to_master": m.get("toMaster", True), "effects_on": m.get("effectsOn", True),
        "channels": [c["name"] for c in document["channels"] if c.get("mixer") == index],
        "receives_from": [names[i] for i, t in enumerate(document["mixer"]) if any(s[0] == index for s in t.get("sends", []))],
    }
    if "eq" in m:
        gain, hz, width = m["eq"][0:3], m["eq"][3:6], m["eq"][6:9]
        result["eq"] = [{"band": b, "gain_db": round(g, 2), "hz": round(h), "width": round(w, 3)}
                        for b, g, h, w in zip(("low", "mid", "high"), gain, hz, width)]
    return result


def _devices(index: int) -> list[dict]:
    return [{"slot": d["target"]["effectIndex"], "name": d["name"], "type": d["type"], "parameters": d["parameterCount"],
             **({} if d["available"] else {"available": False})}
            for d in lynx.call("plugin.inspect")["devices"]
            if d["target"]["kind"] == "effect" and d["target"]["mixerIndex"] == index]


@tool(reads=True)
def get_mixer(track: Ref | None = None) -> dict:
    """Levels, routing, sends, EQ and effects of one mixer track, or of every track in use.

    The list of all tracks leaves out what is at its default: pan 0, not muted or soloed, no sends, sent to the Master and so on.
    An EQ appears only when it boosts or cuts.
    """
    document, _ = lynx.read_document()
    if track is not None:
        index = mixer_index(track, document)
        return {**_strip(document, index), "effects": _effects(document, index)}
    used = _in_use(document)
    effects: dict[int, list[str]] = {}
    for d in lynx.call("plugin.inspect")["devices"]:
        if d["target"]["kind"] == "effect":
            effects.setdefault(d["target"]["mixerIndex"], []).append(d["name"])
    shown = {document["mixer"][i]["name"] for i in used}
    tracks = []
    for i in used:
        strip = {**_strip(document, i), "effects": effects.get(i, [])}
        strip["receives_from"] = [name for name in strip["receives_from"] if name in shown]
        if not any(band["gain_db"] for band in strip.get("eq", [])):
            strip.pop("eq", None)
        strip["sends"] = [{k: v for k, v in send.items() if v is not False} for send in strip["sends"]]
        tracks.append({k: v for k, v in strip.items() if k not in STRIP_DEFAULTS or v != STRIP_DEFAULTS[k]})
    return {"tracks": tracks, "track_count": len(document["mixer"]), "unused_tracks": len(document["mixer"]) - len(used)}


STRIP_DEFAULTS = {"pan": 0, "muted": False, "solo": False, "stereo_separation": 0, "phase_inverted": False, "sends": [], "to_master": True,
                  "effects_on": True, "channels": [], "receives_from": [], "effects": []}


def _in_use(document: dict) -> list[int]:
    """Tracks with a name, a channel or an effect, and those they send to. A send alone does not count: FL Studio
    templates route every empty track to a bus."""
    mixer = document["mixer"]
    used = {0} | {c.get("mixer") for c in document["channels"] if 0 <= c.get("mixer", -1) < len(mixer)}
    used |= {i for i, m in enumerate(mixer) if m["name"] != f"Insert {i}" or m.get("effects")}
    waiting = list(used)
    while waiting:
        for target, _ in mixer[waiting.pop()].get("sends", []):
            if target not in used:
                used.add(target)
                waiting.append(target)
    return sorted(used)


def _effects(document: dict, index: int) -> list[dict]:
    slots = document["mixer"][index].get("effects", [])
    return [{**device, "on": slots[device["slot"]].get("on", True), "mix": slots[device["slot"]].get("mix", 1.0),
             **({"sidechain_from": document["mixer"][slots[device["slot"]]["sidechain"]]["name"]}
                if slots[device["slot"]].get("sidechain", -1) >= 0 else {})} for device in _devices(index)]


@tool()
def set_mixer_track(track: Ref, volume_db: float | None = None, change_db: float | None = None, pan: float | None = None,
                    muted: bool | None = None, solo: bool | None = None, name: str | None = None, color: str | None = None,
                    stereo_separation: float | None = None, invert_phase: bool | None = None, to_master: bool | None = None) -> dict:
    """Change a mixer track. volume_db sets the fader (0 = unity, at most +5.6); change_db moves it by that much.

    pan is -1 to 1. stereo_separation is -1 to 1 as on LYNX's knob. to_master=false stops the direct route to the Master.
    """
    if volume_db is not None and change_db is not None:
        raise ValueError("Give volume_db or change_db, not both")
    state = session()
    index = mixer_index(track, state)
    if change_db is not None:
        now = music.mixer_db(state["mixer"][index]["volume"])
        if now is None:
            raise ValueError("The fader is all the way down; set volume_db instead")
        volume_db = now + change_db
    if pan is not None:
        limit(pan, -1, 1, "pan")
    if stereo_separation is not None:
        limit(stereo_separation, -1, 1, "stereo_separation")
    levels = given(volume=None if volume_db is None else music.mixer_position(volume_db), pan=pan, muted=muted, solo=solo)
    rest = given(name=name, color=color, stereo=stereo_separation, invert=invert_phase, master=to_master)
    if not levels and not rest:
        raise ValueError("Give at least one thing to change")
    if index == 0 and to_master is not None:
        raise ValueError("The Master has no route to itself")
    if rest:
        def change(d: dict) -> None:
            m = d["mixer"][index]
            m.update(levels)
            if name is not None:
                m["name"] = name
            if color is not None:
                m["colour"] = colour(color).lower()
            # LYNX leaves a field out of the file while it has its default value
            for key, value, default in (("stereo", stereo_separation, 0), ("invertPhase", invert_phase, False), ("toMaster", to_master, True)):
                if value is not None:
                    m.pop(key, None)
                    if value != default:
                        m[key] = value
        refused = edit_with_controls(change, "mixer.set", {"index": index, **levels} if levels else {})
    else:
        lynx.write("mixer.set", {"index": index, **levels})
        refused = {}
    document, _ = lynx.read_document() if rest else (None, None)
    if document:
        return {**_strip(document, index), **refused}
    m = session()["mixer"][index]
    return {"index": index, "name": m["name"], "volume_db": music.mixer_db(m["volume"]), "pan": round(m["pan"], 3),
            "muted": m["muted"], "solo": m["solo"]}


@tool()
def add_mixer_tracks(total: int) -> dict:
    """Extend the mixer to this many tracks besides the Master, at most 500. A new LYNX project has 16."""
    limit(total, 1, 500, "total")

    def change(d: dict) -> dict:
        had = len(d["mixer"]) - 1
        if total <= had:
            raise ValueError(f"The mixer has {had} tracks already")
        d["mixer"] += [{"name": f"Insert {i}", "volume": 0.8, "pan": 0.0, "muted": False, "solo": False} for i in range(had + 1, total + 1)]
        return {"added": total - had, "tracks": total}
    return lynx.edit_document(change)


@tool()
def set_track_eq(track: Ref, low_db: float | None = None, mid_db: float | None = None, high_db: float | None = None,
                 low_hz: float | None = None, mid_hz: float | None = None, high_hz: float | None = None) -> dict:
    """Set a mixer track's built-in three-band EQ: gains -18 to 18 dB, frequencies 10 to 16000 Hz. For more bands add "Parametric EQ"."""
    gains, freqs = (low_db, mid_db, high_db), (low_hz, mid_hz, high_hz)
    for value in gains:
        if value is not None:
            limit(value, -18, 18, "gain")
    for value in freqs:
        if value is not None:
            limit(value, 10, 16000, "frequency")

    def change(d: dict) -> dict:
        index = mixer_index(track, d)
        m = d["mixer"][index]
        eq = list(m.get("eq", EQ_DEFAULT))
        for band in range(3):
            if gains[band] is not None:
                eq[band] = gains[band]
            if freqs[band] is not None:
                eq[band + 3] = freqs[band]
        m["eq"] = eq
        return _strip(d, index)
    return lynx.edit_document(change)


EQ_DEFAULT = [0.0, 0.0, 0.0, 90.0, 1500.0, 8000.0, 0.267, 0.267, 0.267]


@tool()
def set_send(source: Ref, destination: Ref, level_db: float = 0.0, pre_fader: bool = False, remove: bool = False) -> dict:
    """Send a mixer track to another, e.g. to a reverb track, or change or remove that send. LYNX refuses feedback loops.

    To feed a sidechain without hearing the source twice, use setup_sidechain.
    """
    limit(level_db, -120, music.MAX_FADER_DB, "level_db")

    def change(d: dict) -> dict:
        a, b = mixer_index(source, d), mixer_index(destination, d)
        if a == b or a == 0:
            raise ValueError("The Master cannot send, and a track cannot send to itself")
        if b == 0:
            raise ValueError("Every track reaches the Master by itself; use set_mixer_track's to_master for that route")
        _send(d["mixer"][a], b, None if remove else music.from_db(level_db), pre_fader)
        return _strip(d, a)
    return lynx.edit_document(change)


def _send(m: dict, target: int, level: float | None, pre: bool) -> None:
    sends = [s for s in m.get("sends", []) if s[0] != target]
    if level is None and len(sends) == len(m.get("sends", [])):
        raise ValueError("There is no such send")
    pres = [t for t in m.get("preSends", []) if t != target]
    if level is not None:
        sends.append([target, level])
        if pre:
            pres.append(target)
    for key, value in (("sends", sends), ("preSends", pres)):
        m.pop(key, None)
        if value:
            m[key] = value


@tool()
def create_bus(name: str, sources: list[Ref], track: Ref | None = None) -> dict:
    """Group mixer tracks: route the sources only through one track, e.g. a "Drum Bus". Uses the first free track unless given."""
    def change(d: dict) -> dict:
        members = [mixer_index(s, d) for s in sources]
        taken = {c.get("mixer") for c in d["channels"]} | {s[0] for m in d["mixer"] for s in m.get("sends", [])}
        if track is not None:
            bus = mixer_index(track, d)
        else:
            free = [i for i, m in enumerate(d["mixer"]) if i > 0 and i not in taken and i not in members
                    and m["name"] == f"Insert {i}" and not m.get("effects")]
            if not free:
                raise ValueError("There is no free mixer track; name one with track, or add some with add_mixer_tracks")
            bus = free[0]
        if bus == 0 or bus in members or 0 in members:
            raise ValueError("The Master cannot be part of a bus, and a bus cannot feed itself")
        d["mixer"][bus]["name"] = name
        for m in members:
            _send(d["mixer"][m], bus, 1.0, False)
            d["mixer"][m]["toMaster"] = False
        return {"bus": bus, "name": name, "sources": [d["mixer"][m]["name"] for m in members]}
    return lynx.edit_document(change)


# --- effects ----------------------------------------------------------------------------------------------------

@tool(reads=True)
def list_effects(query: str | None = None, builtin_only: bool = False) -> dict:
    """Effects that add_effect can use: LYNX's own and the installed plugins. query searches name and maker."""
    items = catalog("effect.catalog", "effects", "effectId", query, builtin_only)
    return {"count": len(items), "effects": items[:300]}


@tool()
def add_effect(track: Ref, effect: str, position: int | None = None) -> dict:
    """Load an effect on a mixer track by the name or id from list_effects. position is its place in the chain; default last."""
    item = choose(catalog("effect.catalog", "effects", "effectId", None, False), effect, "effect")
    index = mixer_index(track)
    result = lynx.write("effect.load", {"mixerIndex": index, "effectId": item["id"], **given(effectIndex=position)})
    slot = result["target"]["effectIndex"]
    return {"track": index, "slot": slot, "effect": item["name"], "parameters": _parameters(_target(index, slot))[:40]}


@tool(destructive=True)
def remove_effect(track: Ref, slot: Ref) -> dict:
    """Remove an effect, by its slot number or name."""
    index = mixer_index(track)
    number = _slot(index, slot)
    lynx.write("effect.remove", {"mixerIndex": index, "effectIndex": number})
    return {"track": index, "effects": _devices(index)}


@tool()
def set_effect(track: Ref, slot: Ref, on: bool | None = None, mix: float | None = None) -> dict:
    """Bypass an effect (on=false) or set its wet/dry mix, 0 to 1."""
    if on is None and mix is None:
        raise ValueError("Give on or mix")
    index = mixer_index(track)
    number = _slot(index, slot)

    def change(d: dict) -> dict:
        effect = d["mixer"][index]["effects"][number]
        if on is not None:
            effect["on"] = on
        if mix is not None:
            effect.pop("mix", None)
            if limit(mix, 0, 1, "mix") != 1:
                effect["mix"] = mix
        return {"track": index, "slot": number, "on": effect["on"], "mix": effect.get("mix", 1.0)}
    return lynx.edit_document(change)


def _slot(track: int, slot: Ref) -> int:
    devices = _devices(track)
    if isinstance(slot, int):
        if not any(d["slot"] == slot for d in devices):
            raise ValueError(f"That track has no effect in slot {slot}")
        return slot
    return devices[find(devices, slot, "effect")]["slot"]


def _target(track: int | None, slot: int | None, channel: int | None = None) -> dict:
    if channel is not None:
        return {"kind": "instrument", "channelIndex": channel}
    return {"kind": "effect", "mixerIndex": track, "effectIndex": slot}


def _raw_parameters(target: dict) -> list[dict]:
    found = []
    while True:
        page = lynx.call("plugin.inspect", {"target": target, "offset": len(found), "limit": 256})
        found += page["parameters"]
        if "nextOffset" not in page:
            return found


def _shown(p: dict) -> dict:
    label = p.get("label") or ""
    shown = p["displayValue"] + (f" {label}" if label and label not in p["displayValue"] else "")
    return {"index": p["index"], "name": p["name"], "value": round(p["value"], 5), "shows": shown,
            **({"steps": steps} if (steps := _steps(p)) else {}), **({"read_only": True} if p["readOnly"] else {})}


def _steps(p: dict) -> int | None:
    """How many positions a plugin's switch or menu has; None for a control that moves freely.

    Only hosted plugins say so. LYNX's own effects take any value and round it themselves.
    """
    count = p.get("numSteps") or 0
    return count if 1 < count < 2**31 - 1 else None


def _snap(p: dict, value: float) -> float:
    """The nearest position of a switch or menu. Between two of them, a plugin may refuse the value or misread it."""
    steps = _steps(p)
    return value if steps is None else int(value * (steps - 1) + 0.5) / (steps - 1)


def _parameters(target: dict) -> list[dict]:
    return [_shown(p) for p in _raw_parameters(target)]


def _device(track: Ref | None, slot: Ref | None, channel: Ref | None) -> dict:
    if channel is not None:
        if track is not None or slot is not None:
            raise ValueError("Give a channel, or a track and slot, not both")
        return _target(None, None, channel_index(channel))
    if track is None or slot is None:
        raise ValueError("Give a mixer track and effect slot, or a channel that hosts a plugin")
    index = mixer_index(track)
    return _target(index, _slot(index, slot))


@tool(reads=True)
def get_parameters(track: Ref | None = None, slot: Ref | None = None, channel: Ref | None = None, query: str | None = None) -> dict:
    """Controls of an effect (track and slot) or of a channel's hosted plugin (channel). value is 0-1; shows is what the plugin displays."""
    found = _parameters(_device(track, slot, channel))
    if query:
        found = [p for p in found if query.lower() in p["name"].lower()]
    return {"count": len(found), "parameters": found[:200]}


@tool()
def set_parameters(values: dict[str, float], track: Ref | None = None, slot: Ref | None = None, channel: Ref | None = None) -> dict:
    """Set controls by name or index, each 0 to 1, e.g. {"Ceiling": 0.9}, as one undo step. Returns what the plugin then shows.

    Switches and menus (those that get_parameters lists with steps) go to their nearest position. To reach a value in dB
    or Hz, use find_parameter_value.
    """
    if not 1 <= len(values) <= 64:
        raise ValueError("Give 1 to 64 values")
    target = _device(track, slot, channel)
    chosen, _ = _set(target, values)
    after = _raw_parameters(target)
    return {"parameters": [_shown(after[i]) for i in chosen]}


def _set(target: dict, values: dict[str, float]) -> tuple[list[int], dict]:
    """The indexes set, and LYNX's reply."""
    def plan():
        seen = lynx.call("status")
        have = _raw_parameters(target)
        changes = {}
        for name, value in values.items():
            index = find(have, name, "parameter")
            changes[index] = {"index": index, "value": _snap(have[index], limit(value, 0, 1, name)),
                              "expectedValue": have[index]["value"]}
        return "plugin.parameters_set", {**lynx.fence(seen), "target": target, "parameters": list(changes.values())}, list(changes)
    reply, chosen = lynx.transact(plan)
    return chosen, reply


@tool()
def find_parameter_value(parameter: str, wanted: float, track: Ref | None = None, slot: Ref | None = None,
                         channel: Ref | None = None) -> dict:
    """Set a control to a displayed number, e.g. parameter "Threshold", wanted -18 (dB), or "Frequency", wanted 250 (Hz).

    It tries values until the display matches, then leaves a single undo step. For controls that only go up or only down.
    """
    target = _device(track, slot, channel)
    have = _raw_parameters(target)
    index = find(have, parameter, "parameter")
    tried = [lynx.call("status")]

    def at(value: float) -> tuple[float | None, dict]:
        reply = _set(target, {str(index): value})[1]
        if reply["revision"] != tried[-1]["revision"]:
            tried.append(reply)
        shown = _raw_parameters(target)[index]
        return _number(shown["displayValue"] + " " + (shown.get("label") or "")), shown

    low, high = 0.0, 1.0
    (a, seen_a), (b, seen_b) = at(low), at(high)
    if a is None or b is None or a == b or not min(a, b) <= wanted <= max(a, b):
        _take_back(tried)
        raise ValueError(f"'{have[index]['name']}' shows {seen_a['displayValue']} to {seen_b['displayValue']}; {wanted} cannot be reached. "
                         "It was put back as it was.")
    best = min(((abs(a - wanted), low), (abs(b - wanted), high)))
    for _ in range(11):
        middle = (low + high) / 2
        value, _ = at(middle)
        if value is None:
            break
        best = min(best, (abs(value - wanted), middle))
        if value == wanted:
            break
        if (value < wanted) == (a < b):
            low = middle
        else:
            high = middle
    _take_back(tried)
    _set(target, {str(index): best[1]})
    return _shown(_raw_parameters(target)[index])


def _take_back(tried: list[dict]) -> None:
    """Undo the trial steps. Each undo is tied to the state the last one left, so it can never reach a user's edit."""
    seen = tried[-1]
    for _ in tried[1:]:
        seen = lynx.call("history.undo", lynx.fence(seen), write=True)


def _number(text: str) -> float | None:
    import re
    match = re.search(r"([-+−]?\d+(?:[.,]\d+)?)\s*(k)?", text)
    if not match:
        return -1e9 if "inf" in text.lower() else None
    return float(match[1].replace(",", ".").replace("−", "-")) * (1000 if match[2] else 1)


@tool()
def setup_sidechain(trigger: Ref, ducked: Ref, effect: str = "Fruity Limiter", level_db: float = 0.0) -> dict:
    """Make one track duck another: e.g. trigger "Kick", ducked "Bass". Makes two undo steps.

    Loads the compressor on the ducked track if it is not there, and feeds it the trigger. Then set its threshold and ratio
    with set_parameters.
    """
    state = session()
    a, b = mixer_index(trigger, state), mixer_index(ducked, state)
    if a == b or a == 0 or b == 0:
        raise ValueError("Give two different tracks, neither of them the Master")
    devices = _devices(b)
    present = [d for d in devices if effect.lower() in d["name"].lower()]
    slot = present[0]["slot"] if present else add_effect(b, effect)["slot"]

    def change(d: dict) -> None:
        if not any(s[0] == b for s in d["mixer"][a].get("sends", [])):
            # A send at zero level carries the signal to the sidechain input only.
            _send(d["mixer"][a], b, 0.0, False)
        d["mixer"][b]["effects"][slot]["sidechain"] = a
    lynx.edit_document(change)
    return {"trigger": state["mixer"][a]["name"], "ducked": state["mixer"][b]["name"], "slot": slot,
            "parameters": _parameters(_target(b, slot))[:40]}


# --- automation -------------------------------------------------------------------------------------------------

@tool(reads=True)
def list_automations() -> dict:
    """Automation clips in the project: what each controls and its points."""
    document, _ = lynx.read_document()
    placed = [c["automation"] for c in lynx.call("playlist.inspect", {"limit": 1000})["clips"] if c["kind"] == "automation"]
    result = []
    for i, a in enumerate(document.get("automations", [])):
        kind, *where = a["target"]
        result.append({"index": i, "name": a["name"], "controls": kind, "target": where, "point_count": len(a["points"]),
                       "points": [{"beat": music.beats(p[0]), "value": p[1]} for p in a["points"][:50]],
                       "clips": placed.count(i)})
    return {"automations": result}


@tool()
def automate(control: Literal["mixer_volume", "mixer_pan", "channel_volume", "channel_pan", "effect_parameter", "effect_mix"],
             target: Ref, points: list[tuple[float, float]], start: float = 0, playlist_track: int = 20, slot: Ref | None = None,
             parameter: str | None = None, name: str | None = None) -> dict:
    """Automate a control over time and place it in the Playlist at start. Makes two undo steps.

    points are [beat, value], beats from the clip's start. Values: dB for volumes, -1 to 1 for pans, 0 to 1 otherwise.
    target is the mixer track or channel; effect_parameter also needs slot and parameter, effect_mix needs slot.
    """
    if len(points) < 2 or points[0][0] != 0 or any(b[0] <= a[0] for a, b in zip(points, points[1:])):
        raise ValueError("Give at least two points, the first at beat 0, each later than the one before")
    state = session()
    is_channel = control.startswith("channel")
    index = channel_index(target, state) if is_channel else mixer_index(target, state)
    label = state["channels" if is_channel else "mixer"][index]["name"]
    number, param = -1, -1
    if control.startswith("effect"):
        if slot is None:
            raise ValueError("Give the effect's slot")
        number = _slot(index, slot)
        if control == "effect_parameter":
            if parameter is None:
                raise ValueError("Give the parameter's name")
            have = _raw_parameters(_target(index, number))
            param = find(have, parameter, "parameter")
            label += f" {have[param]['name']}"
    convert = {"mixer_volume": music.mixer_position, "channel_volume": music.channel_position,
               "mixer_pan": lambda v: (limit(v, -1, 1, "pan") + 1) / 2, "channel_pan": lambda v: (limit(v, -1, 1, "pan") + 1) / 2
               }.get(control, lambda v: limit(v, 0, 1, "value"))
    kind = {"mixer_volume": "mixerVolume", "mixer_pan": "mixerPan", "channel_volume": "channelVolume", "channel_pan": "channelPan",
            "effect_parameter": "effectParam", "effect_mix": "effectMix"}[control]
    title = name or f"{label} {control.split('_')[-1]}"
    entry = {"name": title, "target": [kind, index, number, param], "points": [[music.ticks(b), convert(v), 0.0] for b, v in points]}

    def change(d: dict) -> int:
        d.setdefault("automations", []).append(entry)
        return len(d["automations"]) - 1
    made = lynx.edit_document(change)
    placed = lynx.write("playlist.edit", {"edits": [{"action": "add", "kind": "automation", "automation": made, "track": playlist_track,
                                                     "start": music.ticks(start), "length": music.ticks(points[-1][0])}]})
    return {"automation": made, "name": title, "clip_id": placed["createdClipIds"][0]}


@tool()
def set_automation_points(automation: Ref, points: list[tuple[float, float]]) -> dict:
    """Replace an automation clip's curve. points are [beat, value]; values are LYNX's own 0 to 1, as list_automations shows them."""
    if len(points) < 2 or any(b[0] <= a[0] for a, b in zip(points, points[1:])):
        raise ValueError("Give at least two points in order")

    def change(d: dict) -> dict:
        if not d.get("automations"):
            raise LynxError("The project has no automation")
        index = find(d["automations"], automation, "automation")
        d["automations"][index]["points"] = [[music.ticks(b), limit(v, 0, 1, "value"), 0.0] for b, v in points]
        return {"automation": index, "points": len(points)}
    return lynx.edit_document(change)
