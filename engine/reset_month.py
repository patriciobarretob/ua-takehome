"""Clear May's run history, so May can be closed and graded again from scratch.

What it can delete (each a separate choice, nothing else is ever touched):
  runs        engine/runs/may-*/: one folder per engine run, stage eval or replay (tracer.py). Gitignored,
              local only: deleting them cannot be undone, but nothing reads them except explain.py.
  cache       engine/cache/may/: the model's saved May answers (read.py). Without them, the next
              --read live run asks the model about every May row again (about $0.35 for May). They are
              committed, so `git checkout -- engine/cache/may` brings them back.
  published   portal/public/data/may/: the May the portal shows and the grader reads (eval.py --month may
              grades this folder). Without it the portal shows May "not published" and the grader has
              nothing to grade until the next publish. Committed too, so git restores it.

May only, on purpose: April is the closed reference month. Its saved answers keep their cache keys (read.py)
and its published close is what the portal shows as April, so a fresh start never touches it.

Safe by default: without --yes it only lists what it would delete. Run folders are matched by the exact run id
format tracer.py writes ('may-YYYYMMDDTHHMMSSZ-xxxx'), so no other folder in engine/runs/ can match.

After a fresh start with --cache or --published, the deleted files are uncommitted changes, so a live run
needs --allow-dirty (run.py), or a commit of the deletions first. Both folders are recreated by the next
run: read.py writes answers through common.write_json (which makes the folder), run.py's publish makes
portal/public/data/ and swaps the month folder in whole.

Reads:  engine/runs/, engine/cache/may/, portal/public/data/may/ (listing only).
Writes: deletes what was chosen; nothing else.
Run:    .venv/bin/python engine/reset_month.py                      list May's runs (dry run)
        .venv/bin/python engine/reset_month.py --yes                delete May's runs
        .venv/bin/python engine/reset_month.py --all --yes          runs, saved answers and the published May
        .venv/bin/python engine/reset_month.py --cache --published --keep-published-run --yes
Then:   .venv/bin/python engine/run.py --month may --read live --allow-dirty
        .venv/bin/python engine/eval.py --month may
Tested by engine/tests/test_reset_month.py (temp folders; the real repo is never touched).
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

from common import PUBLISH_DIR, ROOT, RUNS_DIR
from read import CACHE_DIR

MONTH = "may"
# tracer.py's run id: '{month}-{UTC timestamp}-{4 hex}'. Matching it exactly means a folder that merely
# starts with 'may' (or a file) is never taken for a run.
RUN_ID = re.compile(rf"^{MONTH}-\d{{8}}T\d{{6}}Z-[0-9a-f]{{4}}$")


def published_run_id(publish_dir=PUBLISH_DIR):
    """The run id of the May the portal shows (portal/public/data/may/run.json), or None if May is not
    published or the file cannot be read."""
    try:
        return json.loads((Path(publish_dir) / MONTH / "run.json").read_text(encoding="utf-8")).get("run_id")
    except (OSError, ValueError):
        return None


def plan(runs=True, cache=False, published=False, keep_published_run=False,
         runs_dir=RUNS_DIR, cache_dir=CACHE_DIR, publish_dir=PUBLISH_DIR):
    """What a reset would delete: a list of paths, run folders oldest first, then the cache and published
    folders if chosen and present. keep_published_run spares the run folder behind the published May (its
    trace stays for explain.py), and only matters while that May is not itself being deleted."""
    out = []
    keep = published_run_id(publish_dir) if keep_published_run and not published else None
    if runs and Path(runs_dir).is_dir():
        out += sorted(p for p in Path(runs_dir).iterdir() if p.is_dir() and RUN_ID.match(p.name) and p.name != keep)
    for chosen, folder in ((cache, Path(cache_dir) / MONTH), (published, Path(publish_dir) / MONTH)):
        if chosen and folder.is_dir():
            out.append(folder)
    return out


def delete(paths):
    """Delete every folder in paths (whole trees). Returns how many were deleted."""
    for p in paths:
        shutil.rmtree(p)
    return len(paths)


def main(argv=None, runs_dir=RUNS_DIR, cache_dir=CACHE_DIR, publish_dir=PUBLISH_DIR):
    """CLI: list (default) or delete (--yes) May's run history. Exit 0 always, except a bad argument (2).
    The folders default to the repo's; tests pass temp ones."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cache", action="store_true", help="also delete May's saved model answers (engine/cache/may/)")
    ap.add_argument("--published", action="store_true", help="also delete the published May (portal/public/data/may/)")
    ap.add_argument("--all", action="store_true", help="runs, saved answers and the published May")
    ap.add_argument("--keep-published-run", action="store_true",
                    help="keep the run folder behind the published May (ignored when the published May is deleted)")
    ap.add_argument("--yes", action="store_true", help="delete; without it, only list what would go")
    a = ap.parse_args(argv)
    cache, published = a.cache or a.all, a.published or a.all
    paths = plan(cache=cache, published=published, keep_published_run=a.keep_published_run,
                 runs_dir=runs_dir, cache_dir=cache_dir, publish_dir=publish_dir)
    runs = [p for p in paths if p.parent == Path(runs_dir)]
    others = [p for p in paths if p.parent != Path(runs_dir)]
    print(f"May reset: {len(runs)} run folder(s) in engine/runs/"
          + "".join(f", {p.relative_to(ROOT) if p.is_relative_to(ROOT) else p}/" for p in others))
    if not paths:
        print("  nothing to delete")
        return 0
    if not a.yes:
        for p in runs[-5:]:
            print(f"  {p.name}")
        if len(runs) > 5:
            print(f"  ... and {len(runs) - 5} older")
        print("  dry run: nothing deleted. Add --yes to delete.")
        return 0
    delete(paths)
    print(f"  deleted {len(paths)} folder(s)")
    if cache or published:
        print("  the deleted committed files are now uncommitted changes: run with --allow-dirty, or commit first:\n"
              "  .venv/bin/python engine/run.py --month may --read live --allow-dirty")
    return 0


if __name__ == "__main__":
    sys.exit(main())
