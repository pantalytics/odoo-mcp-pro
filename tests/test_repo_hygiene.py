"""Repository hygiene checks.

Keeps the repo within its structural rules: max line count per Python file
(see scripts/check_max_lines.py, also enforced in CI) and files removed in
the open-core split staying removed.
"""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

REMOVED_FILES = [
    "forum-post.md",
    "docs/logo-test.html",
    "docs/ai-grid.html",
    "TODO_auto_detect_api_version.md",
    "mcp_server_odoo/oauth.py",
    "mcp_server_odoo/registry.py",
]


PACKAGE = REPO_ROOT / "mcp_server_odoo"

# Calls that send an HTTP request or build a client, and the argument that must be False.
REDIRECT_ARGUMENT = {"httpx": "follow_redirects", "cffi_requests": "allow_redirects"}
CALLS = {"AsyncClient", "Client", "AsyncSession", "Session", "request", "stream"} | {
    "get", "post", "put", "patch", "delete", "head", "options"
}  # fmt: skip


def redirect_problems(source: str) -> list[str]:
    """Lines that follow redirects, or leave it to the library's default."""
    problems = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        given = {k.arg: k.value for k in node.keywords if k.arg in REDIRECT_ARGUMENT.values()}
        for name, value in given.items():
            if not (isinstance(value, ast.Constant) and value.value is False):
                problems.append(f"line {node.lineno}: {name} is not False")
        func = node.func
        if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)):
            continue
        argument = REDIRECT_ARGUMENT.get(func.value.id)
        if argument and func.attr in CALLS and argument not in given:
            problems.append(f"line {node.lineno}: {func.value.id}.{func.attr} without {argument}")
    return problems


class TestRepoHygiene:
    """Structural checks on the repository itself."""

    def test_max_lines_per_python_file(self):
        """Every tracked Python file stays within the 500-line limit."""
        if not (REPO_ROOT / ".git").exists():
            pytest.skip("not running from a git checkout")
        result = subprocess.run(
            [sys.executable, "scripts/check_max_lines.py"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"check_max_lines.py failed:\n{result.stdout}{result.stderr}"

    def test_removed_files_stay_removed(self):
        """Files deleted in the open-core split must not come back."""
        resurrected = [p for p in REMOVED_FILES if (REPO_ROOT / p).exists()]
        assert not resurrected, f"Files should stay deleted: {resurrected}"

    def test_outbound_http_never_follows_redirects(self):
        """A redirect can lead to a host nobody checked (#159); safe_fetch follows them itself."""
        problems = {
            str(path.relative_to(REPO_ROOT)): found
            for path in sorted(PACKAGE.rglob("*.py"))
            if (found := redirect_problems(path.read_text(encoding="utf-8")))
        }
        assert not problems, f"Pass False explicitly, or use safe_fetch: {problems}"

    @pytest.mark.parametrize(
        "source, count",
        [
            ("httpx.AsyncClient(timeout=1)", 1),
            ("httpx.AsyncClient(follow_redirects=True)", 1),
            ("client.get(url, follow_redirects=True)", 1),
            ("cffi_requests.Session()", 1),
            ("cffi_requests.get(url, allow_redirects=False)", 0),
            ("cache.get(url)", 0),
        ],
    )
    def test_the_redirect_check_sees_unsafe_calls(self, source, count):
        assert len(redirect_problems(source)) == count
