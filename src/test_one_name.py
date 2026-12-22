"""Ingabe has one helper, Sage: whoever uses the app is never told the name of the model behind it (Roger, 2026-12-22).
The screens have the same rule in frontendts/src/lib/oneName.test.ts."""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL = re.compile(r"\b(Claude|Anthropic)\b")


def _said(path: Path) -> list[str]:
    """The words of a Python file that can reach a reader: its texts, without what documents the code or goes to the log."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    kept_quiet = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            kept_quiet.add(id(node.value))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and getattr(node.func.value, "id", "") == "logger":
            kept_quiet.update(id(part) for part in ast.walk(node))
    return [node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in kept_quiet]


def test_the_server_never_says_the_models_name():
    said = {f"{path.relative_to(ROOT)}: {text[:80]}" for path in (ROOT / "src").rglob("*.py")
            if not path.name.startswith("test_") for text in _said(path) if MODEL.search(text)}
    assert said == set()
