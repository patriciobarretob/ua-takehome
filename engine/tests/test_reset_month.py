"""engine/reset_month.py: clearing May's run history touches only what was chosen, and never April.

Every test builds its own engine/runs, engine/cache and portal/public/data in a temp folder; the real repo
is never touched.
Run: .venv/bin/pytest engine/tests/test_reset_month.py
"""
import json

import pytest

import reset_month

# Two May runs (the newer one published), an April run, and folders that only look like runs.
MAY_OLD, MAY_PUB, APR = "may-20261208T150000Z-aaaa", "may-20261208T162427Z-b08f", "apr-20261208T160516Z-51ac"
LOOKALIKES = ("may-notes", "may-20261208T150000Z-zzzz", "mayday")


@pytest.fixture
def repo(tmp_path):
    """A temp repo with May and April runs, saved answers and published data for both months."""
    runs, cache, pub = tmp_path / "runs", tmp_path / "cache", tmp_path / "data"
    for name in (MAY_OLD, MAY_PUB, APR, *LOOKALIKES):
        (runs / name).mkdir(parents=True)
    for month in ("apr", "may"):
        (cache / month).mkdir(parents=True)
        (cache / month / "X-1.json").write_text("{}")
        (pub / month).mkdir(parents=True)
    (pub / "may" / "run.json").write_text(json.dumps({"run_id": MAY_PUB}))
    return {"runs_dir": runs, "cache_dir": cache, "publish_dir": pub}


def names(paths):
    """The last path component of each path, in order."""
    return [p.name for p in paths]


def test_by_default_only_may_run_folders_go(repo):
    """Only folders in tracer.py's exact May run id format: April and look-alikes stay."""
    assert names(reset_month.plan(**repo)) == [MAY_OLD, MAY_PUB]


def test_keep_published_run_spares_the_run_the_portal_shows(repo):
    """--keep-published-run keeps the trace behind the published May, unless that May is deleted too."""
    assert names(reset_month.plan(keep_published_run=True, **repo)) == [MAY_OLD]
    assert MAY_PUB in names(reset_month.plan(keep_published_run=True, published=True, **repo))


def test_all_deletes_may_runs_answers_and_publish_and_never_april(repo):
    """--all: May's runs, saved answers and published folder are gone; every April folder is untouched."""
    paths = reset_month.plan(cache=True, published=True, **repo)
    assert reset_month.delete(paths) == 4
    assert not (repo["cache_dir"] / "may").exists() and not (repo["publish_dir"] / "may").exists()
    assert (repo["cache_dir"] / "apr" / "X-1.json").exists() and (repo["publish_dir"] / "apr").exists()
    assert sorted(p.name for p in repo["runs_dir"].iterdir()) == sorted([APR, *LOOKALIKES])


def test_nothing_to_delete_is_an_empty_plan(tmp_path):
    """No runs folder, no cache, nothing published: nothing planned, no error."""
    assert reset_month.plan(cache=True, published=True, runs_dir=tmp_path / "r",
                            cache_dir=tmp_path / "c", publish_dir=tmp_path / "d") == []


def test_without_yes_nothing_is_deleted(repo, capsys):
    """The CLI's default is a dry run: it lists, deletes nothing, and says how to delete."""
    assert reset_month.main(["--all"], **repo) == 0
    out = capsys.readouterr().out
    assert "2 run folder(s)" in out and "dry run: nothing deleted" in out
    assert (repo["runs_dir"] / MAY_OLD).exists() and (repo["cache_dir"] / "may").exists()


def test_yes_deletes_and_says_the_next_run_needs_allow_dirty(repo, capsys):
    """--all --yes deletes, then points at the live run: the deleted committed files make the tree dirty."""
    assert reset_month.main(["--all", "--yes"], **repo) == 0
    assert "--allow-dirty" in capsys.readouterr().out
    assert not (repo["publish_dir"] / "may").exists()
