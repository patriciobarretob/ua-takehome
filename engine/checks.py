"""Hard checks: invariants every engine run must satisfy, whatever the month.

These do not compare against an answer key (that is eval.py). They check the run against
accounting itself and against the CLAUDE.md output contract, so they work for May, where
nobody has published the right answer. engine/run.py (Phase 5) runs them before publishing:
any problem blocks publish and the portal keeps the last passing run.

Checks (each returns its problems; empty means clean):
  balance    debits equal credits inside every entry.
  contract   every line has exactly one positive side, cents only, an engine Decided By label,
             a Reason, and a Question when it is an Ask Client line (R-14).
  reasons    Reason starts with the id of what decided it: Rule -> an R-nn, Correction -> a C-nn,
             Computation -> any rule or correction id (the math always follows one). The id must exist.
  coverage   every source row ended in exactly one known state (booked, deferred, ...): nothing
             is silently dropped. Each ledger key is loaded once, and no stage tried to overwrite a
             row held out of booking (Tracer.cover records such attempts as overwrite_refused).

Input shapes:
  lines     list of entry lines: {"entry","source_tab","source_id","account","debit","credit",
            "decided_by","reason","question", ...}; amounts are numbers or "" / None.
  coverage  {source_id: {"state": one of COVERAGE_STATES, "month": "2026-06" when deferred,
            "overwrite_refused": [{"state", "stage", ...}] when a stage tried to change a held row, ...}}
Run:  imported (by eval.py and run.py); tested by engine/tests/test_checks.py.
"""
import re
from collections import Counter, defaultdict
from decimal import Decimal

from common import cents

# Every source row must end in one of these (the coverage ledger, written via Tracer.cover()).
#   booked          lines were generated for it this month
#   deferred        belongs to another month by its deciding date (needs "month")
#   duplicate       same document already booked (needs "of": the original's id)
#   booked_earlier  already booked in a closed month (e.g. S-0427 sales were April revenue)
#   quarantined     bad input row, held for a human (load.py validation)
#   unshipped       an invoice a reading says none of has shipped: R-03 books income on shipment, the
#                   month it ships is not known yet, so nothing is booked and it is a review item
#   error           an engine exception isolated to this row; becomes a review item
# Messages are evidence, not transactions, so they are not in the ledger.
COVERAGE_STATES = ("booked", "deferred", "duplicate", "booked_earlier", "quarantined", "unshipped", "error")

# Reason must open with the deciding id, e.g. "C-09: inbound freight is coffee cost" or, for a tag default,
# "T-software_subscription: software_subscription -> 6500 Software; ...".
REASON_ID = re.compile(r"^\s*([RC]-\d{2}|T-[a-z_]+)(?=:|\s|$)")


def check_balance(lines):
    """Return {entry: [debit_cents, credit_cents]} for every entry whose sides differ.
    Groups by the 'entry' id when present, else by source_id (eval feeds lines without entry ids)."""
    tot = defaultdict(lambda: [0, 0])
    for ln in lines:
        k = ln.get("entry") or ln["source_id"]
        tot[k][0] += cents(ln.get("debit"))
        tot[k][1] += cents(ln.get("credit"))
    return {k: v for k, v in tot.items() if v[0] != v[1]}


def has_sub_cent(v):
    """True if an amount has more than 2 decimals (175.64999999999998 from unrounded float math)."""
    if v in (None, ""):
        return False
    d = Decimal(str(v))
    return d != d.quantize(Decimal("0.01"))


def check_contract(lines, rules):
    """The CLAUDE.md output rules, line by line. Returns {source_id: [problem, ...]}.
      - exactly one of debit / credit is a positive amount, as in the approved entries
      - amounts carry at most 2 decimals: the workbook must not need rounding
      - decided_by is one of rules.json decided_by_values. 'Accountant' (human_decided_by) is not
        in that list on purpose: only the portal may write it, so an engine line with it fails here
      - reason is filled in
      - Ask Client lines (decided_by 'Ask Client' or the Ask Client account 1900) carry a question (R-14)
    """
    allowed = rules["decided_by_values"]
    ask_account = rules["accounts"]["ask_client"]
    bad = defaultdict(list)
    for ln in lines:
        where = f"account {ln.get('account')}"
        dr, cr = cents(ln.get("debit")), cents(ln.get("credit"))
        probs = []
        if not ((dr > 0 and cr == 0) or (cr > 0 and dr == 0)):
            probs.append(f"{where}: needs exactly one positive side, got Dr {ln.get('debit')!r} Cr {ln.get('credit')!r}")
        for v in (ln.get("debit"), ln.get("credit")):
            if has_sub_cent(v):
                probs.append(f"{where}: amount {v} has more than 2 decimals")
        if ln.get("decided_by") not in allowed:
            probs.append(f"{where}: decided_by {ln.get('decided_by')!r} is not one of {allowed}")
        if not str(ln.get("reason") or "").strip():
            probs.append(f"{where}: reason is empty")
        is_ask = ln.get("decided_by") == "Ask Client" or int(ln.get("account") or 0) == ask_account
        if is_ask and not str(ln.get("question") or "").strip():
            probs.append(f"{where}: Ask Client line has no question (R-14)")
        if probs:
            bad[ln.get("source_id") or "?"].extend(probs)
    return dict(bad)


def check_reasons(lines, rules):
    """Reason must open with the id that decided the line, and that id must exist in rules.json.
    Rule lines cite an R-nn, Correction lines a C-nn, Tag lines a T-<tag> tag default, Computation lines
    a rule or correction (the math follows one: C-02 loan split, R-09 prepaid spread). Ask Client lines
    are not held to this: they carry their question. Returns {source_id: [problem, ...]}."""
    known = {i["id"] for i in rules["rules"] + rules["corrections"]} | {t["id"] for t in rules["tag_defaults"]}
    want_prefix = {"Rule": "R-", "Correction": "C-", "Tag": "T-", "Computation": ""}
    bad = defaultdict(list)
    for ln in lines:
        prefix = want_prefix.get(ln.get("decided_by"))
        if prefix is None:
            continue
        m = REASON_ID.match(str(ln.get("reason") or ""))
        sid = ln.get("source_id") or "?"
        if not m:
            bad[sid].append(f"account {ln.get('account')}: {ln['decided_by']} reason must start with the deciding id, got {ln.get('reason')!r}")
        elif not m.group(1).startswith(prefix) or (ln["decided_by"] == "Computation" and m.group(1).startswith("T-")):
            want = f"a {prefix}..." if prefix else "a rule or correction id"
            bad[sid].append(f"account {ln.get('account')}: {ln['decided_by']} reason cites {m.group(1)}, expected {want}")
        elif m.group(1) not in known:
            bad[sid].append(f"account {ln.get('account')}: reason cites {m.group(1)}, which is not in rules.json")
    return dict(bad)


def check_coverage(source_ids, coverage):
    """Every source row has exactly one known end state, and the state carries what it needs.
    source_ids: every row's ledger key loaded this month. coverage: the ledger (see module header).
    Returns a list of problems: keys loaded more than once, rows with no state, unknown states,
    deferred without a month, duplicates without the original's id, and ledger ids never loaded.

    Why repeated keys fail: the ledger holds one state per key, so two rows under one key share a
    single state. One of them could be dropped while the ledger still looked complete."""
    probs = []
    counts = Counter(source_ids)
    for sid in sorted(k for k, n in counts.items() if n > 1):
        probs.append(f"{sid}: loaded {counts[sid]} times; two rows share one key, so one could be "
                     "omitted while coverage looks complete")
    for sid in counts:
        c = coverage.get(sid)
        if c is None:
            probs.append(f"{sid}: no coverage state (row was neither booked, deferred nor held)")
            continue
        state = c.get("state")
        for attempt in c.get("overwrite_refused", []):
            # Tracer.cover() kept the held state; a stage still tried to book or re-cover the row.
            probs.append(f"{sid}: held as {state}, but a later stage tried to set {attempt['state']!r}")
        if state not in COVERAGE_STATES:
            probs.append(f"{sid}: unknown coverage state {state!r}")
        elif state == "deferred" and not c.get("month"):
            probs.append(f"{sid}: deferred without the month it belongs to")
        elif state == "duplicate" and not c.get("of"):
            probs.append(f"{sid}: duplicate without the id of the original")
    for sid in sorted(set(coverage) - set(source_ids)):
        probs.append(f"{sid}: in the coverage ledger but was never loaded")
    return probs


# Order matters only for reporting; every check is hard (any problem blocks publish).
HARD_CHECKS = ("balance", "contract", "reasons", "coverage")


def run_hard_checks(lines, rules, source_ids, coverage):
    """Run every hard check. Returns {check name: problems}; all empty means the run may publish."""
    return {
        "balance": check_balance(lines),
        "contract": check_contract(lines, rules),
        "reasons": check_reasons(lines, rules),
        "coverage": check_coverage(source_ids, coverage),
    }


def hard_problems(lines, rules, source_ids, coverage):
    """run_hard_checks as one flat list of 'check: source: problem' strings, for reports and run.json.
    Empty means the run may publish (CLAUDE.md: a run that fails a hard check is not published)."""
    probs = []
    for name, found in run_hard_checks(lines, rules, source_ids, coverage).items():
        # balance / contract / reasons report {source: problems}; coverage reports a flat list.
        if isinstance(found, dict):
            probs += [f"{name}: {key}: {p}" for key, p in found.items()]
        else:
            probs += [f"{name}: {p}" for p in found]
    return probs
