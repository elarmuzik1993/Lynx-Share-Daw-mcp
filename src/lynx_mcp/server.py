"""Entry point: importing the tool modules registers their tools."""
from . import arrange_tools, audio_tools, mix_tools, note_tools, project_tools, sound_tools, structure_tools  # noqa: F401
from .core import mcp


def main() -> None:
    mcp.run()
