"""The CLAUDE.md commenting rule, enforced as a test.

Every Python file in engine/ and engine/tests/ must open with a module docstring, and every
function, method and class (nested ones included) must have a docstring. A missing one fails the
suite, so "I'll add comments later" cannot slip through a phase.
Run: .venv/bin/pytest engine/tests/test_comments.py
"""
import ast
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent
FILES = sorted(ENGINE.glob("*.py")) + sorted((ENGINE / "tests").glob("*.py"))


def missing_docstrings(path):
    """List 'file:line name' for the module and every def/class in it that has no docstring."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    # Repo-relative path for readable failures; files outside the repo (the test's own fixture) keep their name.
    rel = path.relative_to(ENGINE.parent) if path.is_relative_to(ENGINE.parent) else path.name
    out = [] if ast.get_docstring(tree) else [f"{rel}: module docstring"]
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not ast.get_docstring(node):
            out.append(f"{rel}:{node.lineno} {node.name}")
    return out


def test_files_found():
    """Guard against the glob silently matching nothing (the next test would pass vacuously)."""
    names = {p.name for p in FILES}
    assert {"common.py", "tracer.py", "checks.py", "eval.py", "test_comments.py"} <= names


def test_checker_catches_missing_docstrings(tmp_path):
    """The checker itself works: an undocumented module, nested function and method are all reported."""
    src = tmp_path / "bad.py"
    src.write_text("def outer():\n    def inner():\n        pass\n\nclass K:\n    '''ok'''\n    def m(self):\n        pass\n")
    found = missing_docstrings(src)
    assert len(found) == 4  # module, outer, inner, K.m (K itself has one)
    assert any("inner" in f for f in found) and any(" m" in f for f in found)


def test_every_file_and_function_has_a_docstring():
    """No engine module, function, method or class without a docstring."""
    missing = [m for p in FILES for m in missing_docstrings(p)]
    assert not missing, "missing docstrings:\n  " + "\n  ".join(missing)
