"""Tests for engine/preview.py: the local, never-published May preview the portal is built against.

Run: .venv/bin/pytest engine/tests/test_preview.py
"""
from common import load_json
from preview import PREVIEW_DIR, write_preview
from run import PUBLISHED_FILES


def test_preview_writes_the_six_portal_files_outside_the_published_folder(tmp_path):
    """May closes with the fixture readings, passes the gate, and lands in the preview folder with all six
    files; run.json says it was read by the fixture, so the portal can label it a preview."""
    status, path = write_preview("may", preview_dir=tmp_path / "preview", runs_dir=tmp_path / "runs")
    assert status == "passed" and path == tmp_path / "preview" / "may"
    assert sorted(p.name for p in path.iterdir()) == sorted(PUBLISHED_FILES)
    assert load_json(path / "run.json")["read_mode"] == "fixture"


def test_the_preview_folder_is_not_the_published_one():
    """The preview never lands where the deployed portal reads (portal/public/data/)."""
    assert PREVIEW_DIR.name == "preview" and PREVIEW_DIR.parent.name == "public"
