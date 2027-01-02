"""Packaging checks that do not require a Qt runtime."""
from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_gui_entry_point_resources_and_cli_are_preserved():
    contents = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

    assert 'arx = "app.cli:main"' in contents
    assert 'arx-cli = "app.cli:main"' in contents
    assert 'arx-gui = "gui.main:main"' in contents
    assert "lexzee-vault" not in contents
    assert '"PySide6>=6.8"' in contents
    assert 'include = ["app*", "gui*"]' in contents
    assert "resources/styles/*.qss" in contents
    assert "resources/icons/*.svg" in contents
    assert (ROOT / "gui/resources/styles/theme.qss").is_file()
    assert (ROOT / "gui/resources/icons/arx.svg").is_file()
