# lynx-mcp

An MCP server that lets an AI assistant work in the project open in
[LYNX SHARE](https://github.com/Ka1-S/LYNX-SHARE): compose, arrange, mix, automate, render and measure.

It uses LYNX's own [Remote Control API](https://github.com/Ka1-S/LYNX-SHARE/blob/main/docs/REMOTE_CONTROL.md)
(local, authenticated, off by default) and LYNX's command-line export. Nothing is added to LYNX, and the
server makes no internet connections. Tested with LYNX SHARE 0.1.35 on macOS; Windows is untested.

Ask for things like *"make a 16-bar house loop"*, *"duck the bass under the kick"* or
*"is this loud enough for Spotify?"*.

## Set up

You need Python 3.10 or later and LYNX SHARE.

1. Install into an environment of its own and register it with Claude Code:

   ```bash
   python3 -m venv ~/.local/share/lynx-mcp
   ```

   ```bash
   ~/.local/share/lynx-mcp/bin/pip install git+https://github.com/elarmuzik1993/Lynx-Share-Daw-mcp.git
   ```

   ```bash
   claude mcp add -s user lynx -- ~/.local/share/lynx-mcp/bin/lynx-mcp
   ```

2. In LYNX, turn on **Settings › General › Let other apps on this PC control LYNX (Remote API)**.
   (Or let the `launch_lynx` tool start LYNX with it on for that run.)

3. Start a new session and ask for `get_project` to see that it connects.

Other MCP clients can run the same `lynx-mcp` command over stdio.

## Tools

| Area | Tools |
|---|---|
| Project | `get_project` `get_status` `launch_lynx` `set_project` `save_project_copy` `undo` `redo` `get_changes` |
| Transport | `play` `stop` `set_loop` |
| Channels | `list_instruments` `add_channel` `replace_instrument` `set_channel` |
| Patterns and notes | `add_pattern` `clone_pattern` `set_pattern` `get_notes` `write_notes` `write_drums` `write_chords` `transform_notes` `quantize_notes` `humanize_notes` `copy_notes` `delete_notes` `analyze_harmony` |
| Playlist | `get_playlist` `arrange_song` `place_pattern` `place_audio` `edit_clips` `duplicate_clips` `remove_clips` `set_playlist_track` `add_marker` `remove_marker` `set_sections` |
| Mixer | `get_mixer` `set_mixer_track` `set_track_eq` `set_send` `create_bus` `setup_sidechain` |
| Effects and plugins | `list_effects` `add_effect` `remove_effect` `set_effect` `get_parameters` `set_parameters` `find_parameter_value` |
| Automation | `automate` `set_automation_points` `list_automations` `place_automation` |
| Measuring | `measure_mix` `measure_mixer_tracks` `measure_sections` `measure_file` `compare_with_reference` `find_silence` |
| Rendering | `render_audio` `render_stems` `export_project` |
| Anything else | `read_project_json` `edit_project_json` |

## How it behaves

- **Edits** need playback stopped. Each is one undo step (a few tools say they make two). An edit is planned on a
  fresh read of the project, and LYNX refuses it if the project changed meanwhile, so it cannot overwrite the user's work.
- **Measuring and rendering** send a copy of the project to a second, windowless LYNX with a throwaway profile. The
  open project does not need to be saved and does not change.
- **Loudness** follows ITU-R BS.1770-4 and EBU R 128, checked against test signals from EBU Tech 3341 and 3342.

## Limits

LYNX's API does not offer these yet, so they stay with the user: saving the open project, opening another one,
importing new audio files, recording, pausing, and starting playback from a chosen position. Deleting a channel, pattern
or mixer track is left out on purpose: everything in a project refers to them by position.

## Settings

| Variable | Meaning |
|---|---|
| `LYNX_BIN` | The LYNX program, when it is not in the usual place |
| `LYNX_MCP_ALLOWED_PATHS` | Folders the server may read and write files in, separated by `:` (`;` on Windows). Unset: no limit |
| `LYNX_MCP_RENDER_TIMEOUT` | Seconds one render may take (600) |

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

The live tests start their own LYNX in a temporary profile, never the user's, and check results in rendered audio.

## License

[GNU General Public License v3.0](LICENSE)
