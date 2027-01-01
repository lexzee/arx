"""Packaged visual resources for the desktop application."""
from importlib.resources import files
from pathlib import Path


def load_stylesheet() -> str:
    """Load the application theme from its packaged QSS resource."""
    return files("gui.resources.styles").joinpath("theme.qss").read_text(
        encoding="utf-8"
    )


def resource_path(relative_name: str) -> str:
    """Return a filesystem path for an icon used by a Qt widget."""
    return str(Path(__file__).parent / relative_name)
