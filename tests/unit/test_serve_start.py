"""The API starts while someone waits for the app to open (ADR 0059), so `fh serve` must not load
what only the other commands need. A real process, because this one has already loaded it all."""

import re
import subprocess
import sys

# Modules, not seconds: a time limit would fail on a busy machine and pass on a fast one.
NOT_FOR_THE_API = (
    "langgraph", "langchain_core", "langsmith", "anthropic", "mcp", "boto3", "alembic",
    "fantasy_helper.brain", "fantasy_helper.pipeline", "fantasy_helper.cli.main",
)  # fmt: skip


def run(code: str) -> str:
    done = subprocess.run(  # noqa: S603 (our own interpreter, a fixed script)
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stderr
    return re.sub(r"\x1b\[[0-9;]*m", "", done.stdout)  # GitHub's runner gets colored help


def test_serve_starts_without_the_modules_only_other_commands_need() -> None:
    out = run(
        "import sys\n"
        "from fantasy_helper.cli.entry import main\n"
        "sys.argv = ['fh', 'serve', '--help']\n"
        "try:\n    main()\n"
        "except SystemExit as done:\n    assert not done.code\n"
        "print('LOADED', *sys.modules)\n"
    )
    assert "Usage: fh serve" in out  # the same command, by the same name
    loaded = set(out.split("LOADED", 1)[1].split())
    assert "fantasy_helper.api.app" in loaded
    assert not loaded & set(NOT_FOR_THE_API)


def test_every_other_command_still_comes_from_the_full_program() -> None:
    out = run(
        "import sys\nfrom fantasy_helper.cli.entry import main\nsys.argv = ['fh', '--help']\nmain()"
    )
    for command in ("snapshot", "ingest", "run", "serve", "openapi"):
        assert command in out
