"""Only brain/live.py talks to Anthropic's libraries (ADR 0038). Read with `ast`, so a comment, a
string, a combined `import os, anthropic` or a submodule import can't hide or fake one."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "fantasy_helper"
ONLY_HOME = SRC / "brain" / "live.py"
LIBRARIES = {"anthropic", "langchain_anthropic"}


def imported_roots(source: str) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def uses_library(path: Path) -> bool:
    return bool(imported_roots(path.read_text(encoding="utf-8")) & LIBRARIES)


def test_the_reader_sees_every_kind_of_import() -> None:
    assert imported_roots("import os, anthropic") == {"os", "anthropic"}
    assert imported_roots("from anthropic import X") == {"anthropic"}
    assert imported_roots("import anthropic.types") == {"anthropic"}
    assert imported_roots("from langchain_anthropic.chat_models import C") == {
        "langchain_anthropic"
    }
    assert imported_roots("def f():\n    import anthropic as a") == {"anthropic"}
    assert imported_roots("# import anthropic\nx = 'from anthropic import y'") == set()
    assert imported_roots("from . import anthropic") == set()


def test_only_the_live_executor_imports_the_model_libraries() -> None:
    offenders = [
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path != ONLY_HOME and uses_library(path)
    ]
    assert offenders == []


def test_the_live_executor_does_import_them() -> None:
    assert uses_library(ONLY_HOME)


def test_nothing_else_builds_a_chat_client() -> None:
    offenders = []
    for path in SRC.rglob("*.py"):
        if path == ONLY_HOME:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Name) and node.id == "ChatAnthropic") or (
                isinstance(node, ast.Attribute) and node.attr == "ChatAnthropic"
            ):
                offenders.append(str(path.relative_to(SRC)))
                break
    assert offenders == []
