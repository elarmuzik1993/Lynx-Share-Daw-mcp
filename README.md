# lynx-mcp

An MCP server that lets an AI assistant work in the project open in
[LYNX SHARE](https://github.com/Ka1-S/LYNX-SHARE): compose, arrange, mix, automate, render and measure.

It uses LYNX's own [Remote Control API](https://github.com/Ka1-S/LYNX-SHARE/blob/main/docs/REMOTE_CONTROL.md)
(local, authenticated, off by default) and LYNX's command-line export. Nothing is added to LYNX, and the
server makes no internet connections. Tested with LYNX SHARE 0.1.35 on macOS; Windows is untested.

**It must run on the same computer as LYNX.** A hosted copy, such as one started with a directory's "Deploy" button,
cannot reach LYNX.

Ask for things like *"make a 16-bar house loop"*, *"duck the bass under the kick"* or
*"is this loud enough for Spotify?"*.

## Set up

You need Python 3.10 or later, Git and LYNX SHARE.

1. Download and install it:

   ```bash
   git clone https://github.com/elarmuzik1993/Lynx-Share-Daw-mcp.git
   ```

   ```bash
   ./Lynx-Share-Daw-mcp/install.sh
   ```

   On macOS and Linux this installs into `~/.local/share/lynx-mcp` and registers the server with the AI apps it finds:
   Claude Code, Claude Desktop, Codex, Gemini CLI and Cursor. `./install.sh --help` lists the options, such as
   registering with one app only. To update, run `git pull` in the folder, then `install.sh` again.

2. In LYNX, turn on **Settings › General › Let other apps on this PC control LYNX (Remote API)**.
   (Or let the `launch_lynx` tool start LYNX with it on for that run.)

3. Restart the AI app or start a new session, and ask for `get_project` to see that it connects.

Any other MCP client can run `~/.local/share/lynx-mcp/bin/lynx-mcp` over stdio.

## Tools

| Area | Tools |
|---|---|
| Project | `get_project` `get_status` `launch_lynx` `set_project` `save_project_copy` `undo` `redo` `get_changes` |
| Playing | `play` `stop` `set_loop` `preview` `stop_preview` |
| Channels | `list_instruments` `add_channel` `replace_instrument` `set_channel` `delete_channel` |
| Sounds | `shape_synth` `set_arpeggiator` `find_sounds` `add_samples` |
| Patterns and notes | `add_pattern` `clone_pattern` `set_pattern` `delete_pattern` `get_notes` `write_notes` `write_drums` `write_chords` `transform_notes` `quantize_notes` `humanize_notes` `copy_notes` `delete_notes` |
| Harmony | `analyze_harmony` `check_bass` |
| Playlist | `get_playlist` `arrange_song` `place_pattern` `place_audio` `edit_clips` `duplicate_clips` `remove_clips` `set_playlist_track` `add_marker` `remove_marker` `set_sections` |
| Mixer | `get_mixer` `set_mixer_track` `add_mixer_tracks` `set_track_eq` `set_send` `create_bus` `setup_sidechain` |
| Effects and plugins | `list_effects` `add_effect` `remove_effect` `set_effect` `get_parameters` `set_parameters` `find_parameter_value` |
| Automation | `automate` `set_automation_points` `list_automations` `place_automation` |
| Measuring | `check_mix` `measure_mix` `measure_mixer_tracks` `measure_sections` `measure_file` `compare_with_reference` `find_silence` |
| Rendering | `render_audio` `render_stems` `export_project` |
| Anything else | `read_project_json` `edit_project_json` |

## How it behaves

- **Edits** need playback stopped. Each is one undo step (a few tools say they make two). An edit is planned on a
  fresh read of the project, and LYNX refuses it if the project changed meanwhile, so it cannot overwrite the user's work.
- **Measuring and rendering** send a copy of the project to a second, windowless LYNX with a throwaway profile. The
  open project does not need to be saved and does not change.
- **Sounds:** `shape_synth` designs sounds on LYNX's own Synth, from a preset or from scratch. `find_sounds` searches
  your sample folders; `add_samples` puts samples into a copy of the project that you then open, because LYNX does not
  let other apps bring new files into an open one.
- **Hearing it:** `preview` plays any part of the song, or a few tracks alone, from a rendered copy, and leaves LYNX's
  own playhead where it is. `stop` keeps the playhead too, so `play` carries on from there.
- **Mix check:** `check_mix` measures the mix and each track, and lists clipping, phase trouble, lost dynamics, uneven
  balance and tracks that mask each other in the lows.
- **Projects imported from FL Studio** (and songs with an automated tempo) hold a field that LYNX 0.1.35 does not accept in
  edits, so it refuses names, routing, EQ, sections, `shape_synth` and other changes made to the project's data. Tempo, levels,
  notes, clips, effects and parameters still work. `save_project_copy` with `editable=true` writes a copy without the field,
  which can be edited once you open it; its automation follows LYNX's timing instead of FL Studio's. An effect that has a
  title of its own still refuses `set_effect`, though not `set_parameters`.
- **Exporting to FL Studio:** an `.flp` from `export_project` keeps every note. FL has none of LYNX's own instruments and few
  of its effects, so such an instrument becomes an empty channel with its name, notes and mixer track, ready for a plugin of
  your own, and such an effect is left out. The answer lists both. With `sound_as_audio=true`, LYNX's sound is kept as audio clips
  instead, without editable notes; the project then plays from the folder written beside it, by full path. Each `.flp` is read
  back and checked for its notes, muted tracks and audio files.
- **Deleting** a channel or pattern renumbers everything that refers to the ones after it. A project that uses a feature
  the server cannot renumber is refused rather than risked.
- **Harmony:** `analyze_harmony` names the chords in a pattern, with Roman numerals, and `check_bass` finds bass notes
  that clash with them. Both skip drum instruments; when a sampler plays drums, name the channels to read.
- **Switches and menus** of plugins go to their nearest valid position. LYNX's own effects do not report theirs.
- **Loudness** follows ITU-R BS.1770-4 and EBU R 128, checked against test signals from EBU Tech 3341 and 3342.

## Limits

LYNX's API does not offer these yet, so they stay with the user: saving the open project, opening another one,
bringing new audio files into the open project, recording, moving LYNX's own playhead, and editing during playback.

## Settings

| Variable | Meaning |
|---|---|
| `LYNX_BIN` | The LYNX program, when it is not in the usual place |
| `LYNX_MCP_ALLOWED_PATHS` | Folders the server may read and write files in, separated by `:` (`;` on Windows). Unset: no limit |
| `LYNX_MCP_RENDER_TIMEOUT` | Seconds one render may take (600) |
| `LYNX_MCP_SOUND_PATHS` | More folders for `find_sounds`, separated the same way |
| `LYNX_MCP_PLAYER` | The command `preview` plays WAV files with, when the system's own is not found |

## Tests

From a clone of this repository:

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install -e '.[dev]'
```

```bash
.venv/bin/python -m pytest
```

The unit tests also run on Linux, macOS and Windows with every push. The live tests start their own LYNX in a temporary profile, never the user's, and check results in rendered audio.

## License

[GNU General Public License v3.0](LICENSE)
