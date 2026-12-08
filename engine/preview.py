"""Write a local, never-published preview of a month for building and walking the portal.

May is published only after the live model run (run.py --month may --read live). Until then the portal's
review flow has nothing to show, so this closes a month with the hand-written fixture readings
(engine/fixtures/readings_{month}.json) and writes the same six files run.py publishes into
portal/public/preview/{month}/ instead of portal/public/data/. That folder is gitignored, so the deployed site
(which reads data/) never sees it; run.json says read_mode "fixture" and the portal labels the month a
preview. The run must pass the same gate as a real one, or nothing is written.

Reads:  data/csv/, engine/rules.json, engine/fixtures/ (via run.close_month).
Writes: a traced run in engine/runs/{run_id}/ and portal/public/preview/{month}/ (the six portal files).
Run:    .venv/bin/python engine/preview.py [--month apr|may|all]
        then in portal/: npm run dev:preview   (serves the preview folder instead of data/)
Exit:   0 written, 1 the gate failed (nothing written), 2 inputs missing.
Tested by engine/tests/test_preview.py.
"""
import argparse
import sys

from common import CSV_DIR, ROOT
from load import LoadError
from run import EXIT_FAILED, EXIT_INPUTS, EXIT_OK, close_month, dirty_refusal, publish
from tracer import dirty_paths

# Served by the dev server at /preview/{month}/...; gitignored (never deployed).
PREVIEW_DIR = ROOT / "portal" / "public" / "preview"


def write_preview(month_key, preview_dir=PREVIEW_DIR, runs_dir=None, csv_dir=None):
    """Close one month with the fixture readings and, if the gate passes, swap its files into
    preview_dir/{month}/ (run.publish's atomic swap, pointed at the preview folder). Returns
    (status, path or None)."""
    result, t = close_month(month_key, read="fixture", publish_it=False, runs_dir=runs_dir, csv_dir=csv_dir,
                            quiet=True)
    if result["status"] != "passed":
        return result["status"], None
    return "passed", publish(month_key, t.dir / "outputs", t.dir, t.run_id, preview_dir)


def main():
    """CLI: write the preview for one month or both. Exit codes in the module header."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--month", choices=("apr", "may", "all"), default="all")
    a = ap.parse_args()
    if not (CSV_DIR / "Apr_Entries.csv").exists():
        print(f"missing {CSV_DIR}: run engine/export_csv.py first")
        sys.exit(EXIT_INPUTS)
    # A preview neither calls the model nor publishes, so uncommitted changes only warn (run.dirty_refusal).
    _, message = dirty_refusal("fixture", False, dirty_paths())
    if message:
        print(f"PREVIEW: {message}")
    failed = False
    for key in (["apr", "may"] if a.month == "all" else [a.month]):
        try:
            status, path = write_preview(key)
        except LoadError as e:
            print(f"PREVIEW {key.upper()}: cannot load: {e}")
            sys.exit(EXIT_INPUTS)
        print(f"PREVIEW {key.upper()}: " + (f"written to {path}" if path else f"gate {status}, nothing written"))
        failed |= path is None
    sys.exit(EXIT_FAILED if failed else EXIT_OK)


if __name__ == "__main__":
    main()
