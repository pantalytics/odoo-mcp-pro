"""The package version is declared in four places (``__version__``,
``server.SERVER_VERSION``, ``pyproject.toml`` and the Claude plugin's
``.claude-plugin/plugin.json``). They must stay in
lockstep. A footer once showed a stale version because ``SERVER_VERSION``
was bumped separately and lagged; these tests stop that from recurring.
"""

import json
import pathlib
import re

from mcp_server_odoo import __version__
from mcp_server_odoo.server import SERVER_VERSION


def test_server_version_matches_package_version():
    assert SERVER_VERSION == __version__


def test_pyproject_version_matches_package_version():
    root = pathlib.Path(__file__).resolve().parent.parent
    text = (root / "pyproject.toml").read_text()
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert match, "no version found in pyproject.toml"
    assert match.group(1) == __version__


def test_claude_plugin_version_matches_package_version():
    """The Claude plugin (`.claude-plugin/plugin.json`) ships with the package."""
    root = pathlib.Path(__file__).resolve().parent.parent
    manifest = json.loads((root / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["version"] == __version__
