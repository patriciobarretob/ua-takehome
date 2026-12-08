# How to run the system locally

Because of the nature of the system, the engine does not run on the deployed Vercel version (the portal only reads the JSON the engine published), but you can download the repo and re-run everything by following these instructions. Run every command from the repo root.

\* AI was used to generate these instructions

## What you need

- Python 3.11+ and [uv](https://docs.astral.sh/uv/) (or plain `pip` in a virtualenv)
- Node 20+ for the portal
- No API key: every model answer is committed in `engine/cache/`, so runs replay them with no calls and no cost. A key is only needed for the optional live run at the end.

## 1. Set up (once)

```bash
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -r engine/requirements.txt
cd portal && npm install && cd ..
```

## 2. Close April

This prints the grade against Apr Entries and the Corrected P&L, then publishes to the portal.

```bash
.venv/bin/python engine/run.py --month apr
```

## 3. Close May

```bash
.venv/bin/python engine/run.py --month may
```

Steps 2 and 3 publish again, so `git diff` shows new run ids in `portal/public/data/*/run.json` and `decisions.json`; the books themselves are identical. Add `--no-publish` to run all the checks without touching the published data.

## 4. Grade (evals)

```bash
.venv/bin/python engine/eval.py --month apr   # against Apr Entries and the Corrected P&L
.venv/bin/python engine/eval.py --month may   # against engine/may_expected.json
```

### Optional: the reasoning behind any single row

```bash
.venv/bin/python engine/explain.py --month may CC-506
```

### Optional: the tests

```bash
.venv/bin/pytest engine/tests
(cd portal && npm test)
```

## 5. Open the portal

Here you can view all of April and May, resolve the pending items for May, and sign off: once every item is resolved, signing off downloads the filled workbook. Review decisions are kept in the browser until then. The same portal is live at https://ua-takehome.vercel.app.

```bash
cd portal && npm run dev
```

Then open http://localhost:3000.

## Optional: run May with live model calls

Copy `.env.example` to `.env` and add `ANTHROPIC_API_KEY`. Then clear May's runs, saved answers and published data, and close it again with the model reading every row (23 calls, about $0.33):

```bash
.venv/bin/python engine/reset_month.py --all --yes
.venv/bin/python engine/run.py --month may --read live --allow-dirty
```

`--allow-dirty` is needed because the reset deletes committed files; the run is recorded as having uncommitted changes. `git checkout -- engine/cache/may portal/public/data/may` restores the committed May.
