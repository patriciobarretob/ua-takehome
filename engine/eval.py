"""Diff the engine's April output against the approved April workbook.

April is the learning set: the human accountant's final entries ('Apr Entries') and
corrected P&L ('Apr P&L', Corrected column) are the answer key. The engine must
reproduce them exactly before it is trusted on May.

Checks (every one must be clean for PASS):
  1. Rules:    engine/rules.json still matches the 'Firm Rules' and 'Apr Corrections' tabs word for
               word, every override points at a real id, every account exists in the Chart of Accounts.
  2. Entries:  every (source id, account) carries the same debit and credit as 'Apr Entries'.
               Month-end lines (Source Tab "Month end") are pooled and compared per account, because
               their ids (ADJ-1, ADJ-2, ...) are only a counter.
  3. Balance:  debits equal credits inside every generated entry (accounting invariant, not a diff).
  4. P&L:      every account line and total equals the 'Corrected' column of 'Apr P&L'.
  5. Contract: every generated line follows the CLAUDE.md output rules: one positive side, cents only,
               a valid Decided By, a Reason, and a Question on Ask Client lines (R-14).
  6. Reasons:  every Rule, Correction and Computation line's Reason opens with the id that decided it,
               of the right kind (Rule -> R-nn, Correction -> C-nn), and that id exists in rules.json.
               Without this, a line could match April's numbers while claiming the wrong provenance.

Generated files (written by the engine; paths overridable):
  portal/public/data/apr/entries.json  list of lines
      {"entry","source_tab","source_id","date","description","account","account_name",
       "debit","credit","decided_by","reason","question","read_by","tag", ...}
      date, description, account_name, read_by and tag are not graded here.
  portal/public/data/apr/pnl.json
      {"lines": {"4000": 17170.0, ...}, "totals": {"Total Income": ..., "Gross Profit": ..., "Net Income": ...}}
      Sign convention is the workbook's: income credit-positive (4900 is negative), COGS and expenses debit-positive.
      Totals use the workbook labels: Total Income, Total Cost of Goods Sold, Gross Profit, Total Expenses, Net Income.

Expected values come from data/csv/ (run engine/export_csv.py first) and engine/rules.json.
Money helpers and CSV reading come from engine/common.py; the balance, contract and reasons checks
are the engine's own hard checks (engine/checks.py), so the referee and the engine can never disagree
on what "balanced", "valid line" or "cites its rule" means.

May has no answer key in the workbook. --month may grades the published May against
engine/may_expected.json, the accountant's own hand-written reading of May (engine/eval_may.py:
disagreements, unsure records, Ask Client questions side by side, sources not covered).

Usage:
  python engine/eval.py [--entries PATH] [--pnl PATH]            # April (the default)
  python engine/eval.py --selftest      # proves each check catches what it should; needs no engine
  python engine/eval.py --month may [--expected PATH] [--dir FOLDER]
Exit code: 0 all clean, 1 problems found (May: disagreements), 2 inputs missing (May: or nothing expected yet).
"""
import argparse
import copy
import re
import sys
from collections import defaultdict
from pathlib import Path

from checks import check_balance, check_contract, check_reasons
from common import (CSV_DIR, MONTH_END, PUBLISH_DIR, RULES_PATH, account_names, cents, load_json, money,
                    parse_date, read_table)

# Where the engine is expected to write April. Override with --entries / --pnl.
DEFAULT_ENTRIES = PUBLISH_DIR / "apr" / "entries.json"
DEFAULT_PNL = PUBLISH_DIR / "apr" / "pnl.json"
# Subtotal rows of the P&L, compared by label (they have no account number).
TOTAL_LABELS = ["Total Income", "Total Cost of Goods Sold", "Gross Profit", "Total Expenses", "Net Income"]
# Order the report prints the checks in; also the keys of evaluate()'s result.
CHECKS = ["rules", "entries", "balance", "pnl", "contract", "reasons"]


# ---------- the answer key ----------

def expected_lines():
    """Every journal line of 'Apr Entries' (one row per account per entry).
    date and correction (the tab's Correction column, e.g. 'C-03, C-09') are not graded; the selftest
    uses them to give its golden copy the provenance the accountant recorded."""
    return [{"entry": r["Entry"], "source_tab": r["Source Tab"], "source_id": r["Source ID"], "date": r["Date"],
             "account": int(r["Account"]), "debit": r["Debit"], "credit": r["Credit"], "correction": r["Correction"]}
            for r in read_table("Apr_Entries.csv")]


def expected_pnl():
    """The 'Corrected' column of 'Apr P&L' (not 'First Close').
    Returns ({account: cents}, {total label: cents}). Section headers have no value and are skipped."""
    lines, totals = {}, {}
    for r in read_table("Apr_P_L.csv"):
        label, val = r["Account"], r["Corrected"]
        if val == "":
            continue  # section header such as "Income" or "Expenses"
        m = re.match(r"^(\d{4})\b", label)  # account rows start with the 4-digit number
        if m:
            lines[int(m.group(1))] = cents(val)
        else:
            totals[label] = cents(val)
    return lines, totals


# ---------- check 1: rules.json is faithful to the workbook ----------

# rules.json field -> 'Apr Corrections' column it must equal word for word.
CORRECTION_FIELDS = {"issued": "Date", "original_entry": "Original Entry", "treatment": "New Correction",
                     "reason": "Reason", "trigger": "When to Apply", "effective_from": "Effective From"}


def lint_rules(rules):
    """rules.json is edited by hand, so check it has not drifted from the workbook:
    every rule and correction present with verbatim text and dates, no ids the workbook lacks,
    every override resolvable, every account number real. Returns a list of problems."""
    probs = []
    items = rules["rules"] + rules["corrections"]
    by_id = {i["id"]: i for i in items}

    sheet_rules = {r["Rule"]: r for r in read_table("Firm_Rules.csv")}
    for rid, row in sheet_rules.items():
        got = by_id.get(rid)
        if got is None:
            probs.append(f"{rid} is in the Firm Rules tab but not in rules.json")
        elif (got["trigger"], got["treatment"]) != (row["Trigger Condition"], row["Treatment"]):
            probs.append(f"{rid}: trigger/treatment differ from the Firm Rules tab")

    sheet_corr = {r["ID"]: r for r in read_table("Apr_Corrections.csv")}
    for cid, row in sheet_corr.items():
        got = by_id.get(cid)
        if got is None:
            probs.append(f"{cid} is in the Apr Corrections tab but not in rules.json")
            continue
        for field, col in CORRECTION_FIELDS.items():
            if got.get(field) != row[col]:
                probs.append(f"{cid}: {field} is {got.get(field)!r}, the sheet says {row[col]!r}")

    for extra in sorted(set(by_id) - set(sheet_rules) - set(sheet_corr)):
        probs.append(f"{extra} is in rules.json but in neither workbook tab")

    for i in items:
        for o in i["overrides"]:
            if o not in by_id:
                probs.append(f"{i['id']} overrides {o}, which does not exist")

    # Only fields that hold account numbers are checked; thresholds such as 2500 or 1000
    # look like account numbers but are amounts.
    coa = set(account_names())
    used = [("accounts." + k, v) for k, v in rules["accounts"].items()]
    used += [(i["id"], i["action"]["account"]) for i in items if i["action"].get("account") is not None]
    for where, a in used:
        if a not in coa:
            probs.append(f"{where}: account {a} is not in the Chart of Accounts")
    return probs


# ---------- check 2: entries vs Apr Entries ----------

def line_key(ln):
    """(group, account) used to compare a line. The group is the source id, except that
    all month-end lines share the group 'Month end': their ADJ-n ids are just a counter,
    so an engine that numbers them in another order is still right."""
    group = MONTH_END if ln.get("source_tab") == MONTH_END else ln["source_id"]
    return group, int(ln["account"])


def aggregate(lines):
    """(group, account) -> [debit_cents, credit_cents].
    Comparing per (group, account) rather than per row makes the diff independent of line order.
    Debits and credits are summed separately, so the engine must present one net line per
    account the way the approved entries do (S-0413 gift cards are Dr 10, not Dr 60 / Cr 50)."""
    agg = defaultdict(lambda: [0, 0])
    for ln in lines:
        k = line_key(ln)
        agg[k][0] += cents(ln.get("debit"))
        agg[k][1] += cents(ln.get("credit"))
    return agg


def diff_entries(exp_lines, got_lines):
    """Compare expected vs generated lines.
    Returns {group: [(kind, account, expected, got), ...]}; an empty dict means a perfect match.
    kind is MISSING (expected, not generated), EXTRA (generated, not expected) or WRONG (amounts differ)."""
    exp, got = aggregate(exp_lines), aggregate(got_lines)
    bad = defaultdict(list)
    for key in sorted(set(exp) | set(got)):
        group, acct = key
        e, g = exp.get(key), got.get(key)
        if e is not None and g is None:
            bad[group].append(("MISSING", acct, e, None))
        elif e is None and g is not None:
            bad[group].append(("EXTRA", acct, None, g))
        elif e != g:
            bad[group].append(("WRONG", acct, e, g))
    return dict(bad)


# ---------- check 3: debits = credits ----------
# check_balance comes from engine/checks.py: it checks the engine against accounting itself,
# not against April, so it is shared with the engine's own pre-publish checks.


# ---------- check 4: P&L vs the Corrected column ----------

def diff_pnl(exp_lines, exp_totals, got):
    """Compare account lines and totals. Returns [(label, expected_cents, got_cents), ...].
    A generated account that is absent counts as 0 (the workbook lists zero accounts such as
    6050 Contract Labor), but a missing total is reported as 'none'."""
    got_lines = {int(k): cents(v) for k, v in got.get("lines", {}).items()}
    got_totals = {k: cents(v) for k, v in got.get("totals", {}).items()}
    bad = []
    for a in sorted(set(exp_lines) | set(got_lines)):
        e, g = exp_lines.get(a, 0), got_lines.get(a, 0)
        if e != g:
            bad.append((str(a), e, g))
    for t in TOTAL_LABELS:
        e, g = exp_totals.get(t), got_totals.get(t)
        if e != g:
            bad.append((t, e, g))
    return bad


# ---------- check 5: CLAUDE.md output contract ----------
# check_contract comes from engine/checks.py (one positive side, cents only, a valid Decided By,
# a Reason, a Question on Ask Client lines per R-14), shared with the engine's pre-publish checks.


# ---------- check 6: Reason cites what decided the line ----------
# check_reasons comes from engine/checks.py. The contract only asks for a non-empty Reason; this
# asks that it name a real rule or correction of the kind Decided By claims, so the April gate
# verifies provenance, not just amounts.


# ---------- running and reporting ----------

def evaluate(got_lines, pnl_got, rules):
    """Run every check. Returns {check name: problems}; every value empty means PASS.
    Kept apart from printing so the selftest can see exactly which checks fired."""
    exp_pl, exp_tot = expected_pnl()
    return {
        "rules": lint_rules(rules),
        "entries": diff_entries(expected_lines(), got_lines),
        "balance": check_balance(got_lines),
        "pnl": diff_pnl(exp_pl, exp_tot, pnl_got),
        "contract": check_contract(got_lines, rules),
        "reasons": check_reasons(got_lines, rules),
    }


def fmt_side(v):
    """[debit, credit] cents -> 'Dr 180.00 Cr 0.00'; None (line absent) -> 'none'."""
    return "none" if v is None else f"Dr {money(v[0])} Cr {money(v[1])}"


def report(res, got_lines, pnl_got, rules):
    """Print every problem of every check, grouped so one bad source reads as one block."""
    names = account_names()

    print("RULES (engine/rules.json vs Firm Rules and Apr Corrections)")
    for p in res["rules"]:
        print(f"  {p}")
    if not res["rules"]:
        print(f"  matches the workbook ({len(rules['rules'])} rules, {len(rules['corrections'])} corrections)")

    print("ENTRIES vs Apr Entries")
    exp_groups = {line_key(ln)[0] for ln in expected_lines()}
    got_groups = {line_key(ln)[0] for ln in got_lines}
    for group in sorted(res["entries"]):
        if group not in got_groups:
            note = "  (no lines generated for this source)"
        elif group not in exp_groups:
            note = "  (not in Apr Entries)"
        else:
            note = ""
        print(f"  {group}{note}")
        for kind, acct, e, g in res["entries"][group]:
            print(f"    {kind:<8} {acct} {names.get(acct, '?'):<30} expected {fmt_side(e):<28} got {fmt_side(g)}")
    bad_expected = exp_groups & set(res["entries"])
    extra = set(res["entries"]) - exp_groups
    print(f"  {len(exp_groups) - len(bad_expected)}/{len(exp_groups)} sources match"
          + (f", {len(extra)} unexpected sources" if extra else ""))

    print("BALANCE (debits = credits per generated entry)")
    for k, (d, c) in sorted(res["balance"].items()):
        print(f"  {k}: Dr {money(d)} vs Cr {money(c)}")
    print(f"  {'all entries balance' if not res['balance'] else str(len(res['balance'])) + ' entries unbalanced'}")

    print("P&L vs Apr P&L (Corrected)")
    for label, e, g in res["pnl"]:
        a = int(label) if label.isdigit() else None
        title = f"{label} {names[a]}" if a in names else label
        print(f"  {title:<36} expected {money(e) if e is not None else 'none':>12}  got {money(g) if g is not None else 'none':>12}")
    n = len(set(expected_pnl()[0]) | set(int(k) for k in pnl_got.get("lines", {}))) + len(TOTAL_LABELS)
    print(f"  {n - len(res['pnl'])}/{n} lines and totals match")

    print("CONTRACT (Decided By, Reason, Question, amounts)")
    for sid in sorted(res["contract"]):
        for p in res["contract"][sid]:
            print(f"  {sid}: {p}")
    print(f"  {'all ' + str(len(got_lines)) + ' lines comply' if not res['contract'] else str(len(res['contract'])) + ' sources break the contract'}")

    print("REASONS (Reason opens with the rule or correction that decided the line)")
    for sid in sorted(res["reasons"]):
        for p in res["reasons"][sid]:
            print(f"  {sid}: {p}")
    print(f"  {'every Rule, Correction and Computation line cites a real id' if not res['reasons'] else str(len(res['reasons'])) + ' sources cite the wrong or no id'}")

    failed = [c for c in CHECKS if res[c]]
    print("PASS" if not failed else "FAIL: " + ", ".join(f"{c} ({len(res[c])})" for c in failed))


def run(entries_path, pnl_path):
    """Evaluate the engine's April files and print the report. Returns the number of problems (0 = PASS)."""
    rules = load_json(RULES_PATH)
    got_lines, pnl_got = load_json(entries_path), load_json(pnl_path)
    res = evaluate(got_lines, pnl_got, rules)
    report(res, got_lines, pnl_got, rules)
    return sum(len(v) for v in res.values())


# ---------- selftest ----------
# eval.py is the project's referee, so a bug here would silently pass a wrong engine.
# The selftest feeds it known-good and deliberately broken data and checks that exactly
# the targeted checks fire. Asserting the exact set matters: a loose "something fired"
# once let a broken entries diff hide behind the balance check.

def golden_pnl(lines):
    """Build a P&L from entry lines alone, in the engine's pnl.json shape.
    Using this as the 'generated' P&L in the selftest also proves that Apr Entries
    really sums to the Corrected column (the answer key is self-consistent)."""
    net = defaultdict(int)
    for ln in lines:
        net[int(ln["account"])] += cents(ln["debit"]) - cents(ln["credit"])
    # Income (4xxx) is shown credit-positive; COGS and expenses debit-positive.
    pl = {a: (-v if a < 5000 else v) for a, v in net.items() if a >= 4000}
    inc = sum(v for a, v in pl.items() if a < 5000)
    cogs = sum(v for a, v in pl.items() if 5000 <= a < 6000)
    exp = sum(v for a, v in pl.items() if a >= 6000)
    totals = {"Total Income": inc, "Total Cost of Goods Sold": cogs, "Gross Profit": inc - cogs,
              "Total Expenses": exp, "Net Income": inc - cogs - exp}
    return {"lines": {str(a): v / 100 for a, v in pl.items()}, "totals": {k: v / 100 for k, v in totals.items()}}


def golden_provenance(ln, by_id):
    """(decided_by, reason) for one Apr Entries line, from the accountant's Correction column.

    The column can list several ids ('C-03, C-09' on B-404) and can name a correction that was
    noted but not yet in force. Which one decided the line:
      - drop corrections whose effective_from is after the line's date: C-13 is tagged on the April
        Pingmail charge CC-417 but starts 2026-06-01, so it did not decide that line;
      - drop corrections another listed id overrides (C-09 overrides C-03: inbound freight is coffee);
      - of what is left, the last listed wins (the column lists oldest first; R-02 newest wins).
    No live correction means the line follows the firm rules; R-01 (accrual basis, every entry)
    stands in as the citation, since the column does not say which rule."""
    ids = [i.strip() for i in ln.get("correction", "").split(",") if i.strip()]
    live = [i for i in ids if parse_date(by_id[i]["effective_from"]) <= parse_date(ln["date"])]
    overridden = {o for i in live for o in by_id[i]["overrides"]}
    winners = [i for i in live if i not in overridden]
    if not winners:
        return "Rule", "R-01: golden copy of Apr Entries"
    return "Correction", f"{winners[-1]}: golden copy of Apr Entries"


def selftest():
    """Run the referee against golden and broken outputs. Returns 0 if every verdict is right."""
    rules = load_json(RULES_PATH)
    by_id = {i["id"]: i for i in rules["rules"] + rules["corrections"]}
    # The "perfect engine": Apr Entries, plus the metadata the contract requires and the provenance
    # the accountant recorded, so the reasons check is exercised on realistic Rule and Correction lines.
    base = []
    for ln in expected_lines():
        decided_by, reason = golden_provenance(ln, by_id)
        base.append(dict(ln, decided_by=decided_by, reason=reason, question=""))
    pl = golden_pnl(base)
    exp_pl, exp_tot = expected_pnl()
    failures = []

    def check(name, cond):
        """Print one selftest verdict and remember failures."""
        print(f"  {'ok  ' if cond else 'FAIL'} {name}")
        if not cond:
            failures.append(name)

    def fired(lines, pnl=pl, rulebook=rules):
        """Names of the checks that report problems for this output."""
        return {k for k, v in evaluate(lines, pnl, rulebook).items() if v}

    def line(lines, sid, acct):
        """The single line of a source id on an account (to mutate it)."""
        return next(ln for ln in lines if ln["source_id"] == sid and ln["account"] == acct)

    print("selftest")
    check("answer key is self-consistent: Apr Entries sums to the Corrected P&L", not diff_pnl(exp_pl, exp_tot, pl))
    check("golden output passes every check", fired(base) == set())

    # Entries: each mutation below still balances, so only the entries diff can catch it.
    m = copy.deepcopy(base)  # first-close loan error: all $760 to Interest (C-02)
    m.remove(line(m, "K-408", 2500)); line(m, "K-408", 6150)["debit"] = 760
    check("missing line -> entries only", fired(m) == {"entries"})

    m = copy.deepcopy(base)
    line(m, "K-401", 6400)["debit"] = 3199.99; line(m, "K-401", 1000)["credit"] = 3199.99
    check("wrong amount -> entries only", fired(m) == {"entries"})

    m = copy.deepcopy(base) + [dict(base[0], entry="A-999", source_id="K-499", account=a, debit=d, credit=c)
                               for a, d, c in ((6250, 10, ""), (1000, "", 10))]
    check("extra source -> entries only", fired(m) == {"entries"})

    m = copy.deepcopy(base); line(m, "K-413", 3000)["account"] = 6050  # first-close error (C-04)
    check("wrong account -> entries only", fired(m) == {"entries"})

    m = [ln for ln in base if ln["source_id"] != "B-412"]
    check("source never generated -> entries only", fired(m) == {"entries"})

    m = copy.deepcopy(base)  # same accounting, month-end entries numbered in another order
    for ln in m:
        ln["source_id"] = {"ADJ-1": "ADJ-3", "ADJ-3": "ADJ-1"}.get(ln["source_id"], ln["source_id"])
    check("month-end ADJ ids renumbered -> still passes", fired(m) == set())

    m = copy.deepcopy(base); line(m, "K-401", 1000)["credit"] = 3200.01
    check("unbalanced entry -> entries and balance", fired(m) == {"entries", "balance"})

    p = copy.deepcopy(pl); p["totals"]["Net Income"] += 0.01
    check("P&L total off by one cent -> pnl only", fired(base, p) == {"pnl"})
    p = copy.deepcopy(pl); p["lines"]["6100"] = 6000  # first-close insurance, before C-01
    check("P&L line wrong -> pnl only", fired(base, p) == {"pnl"})

    m = copy.deepcopy(base); line(m, "K-401", 6400)["decided_by"] = ""
    check("missing Decided By -> contract only", fired(m) == {"contract"})
    m = copy.deepcopy(base); line(m, "K-401", 6400).update(decided_by="Ask Client", question="")
    check("Ask Client without a question -> contract only", fired(m) == {"contract"})
    m = copy.deepcopy(base); line(m, "K-408", 6150)["debit"] = 180.004  # rounds to 180.00, so only the contract sees it
    check("amount with sub-cent noise -> contract only", fired(m) == {"contract"})

    # Reasons: right numbers, wrong provenance. The contract is satisfied (the Reason is not empty),
    # so only the reasons check can catch these.
    m = copy.deepcopy(base); line(m, "K-401", 6400)["reason"] = "R-99: rent for April"
    check("reason cites an id not in rules.json -> reasons only", fired(m) == {"reasons"})
    m = copy.deepcopy(base); line(m, "K-408", 6150)["reason"] = "R-01: loan payment"  # K-408 is a C-02 line
    check("Correction line citing a firm rule -> reasons only", fired(m) == {"reasons"})
    m = copy.deepcopy(base); line(m, "K-401", 6400)["reason"] = "monthly rent"
    check("Rule line whose reason names no id -> reasons only", fired(m) == {"reasons"})

    r = copy.deepcopy(rules); r["rules"][5]["treatment"] = "Packaging"  # someone "fixes" R-06 by hand
    check("rules.json text edited away from the sheet -> rules only", fired(base, rulebook=r) == {"rules"})
    r = copy.deepcopy(rules); r["corrections"][0]["overrides"] = ["R-99"]
    check("override pointing at a missing id -> rules only", fired(base, rulebook=r) == {"rules"})

    print("selftest " + ("PASS" if not failures else f"FAIL ({len(failures)})"))
    return 1 if failures else 0


def main():
    """CLI entry point: check inputs exist, then run the selftest, grade the engine's April output, or
    (--month may) grade the published May against engine/may_expected.json via eval_may.py."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--month", choices=("apr", "may"), default="apr")
    ap.add_argument("--entries", default=str(DEFAULT_ENTRIES))
    ap.add_argument("--pnl", default=str(DEFAULT_PNL))
    ap.add_argument("--expected", help="--month may: the expectation file (default engine/may_expected.json)")
    ap.add_argument("--dir", help="--month may: the folder holding May's files (default portal/public/data/may)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    # Exit 2 (not 1) when inputs are missing, so "nothing to grade" is distinguishable from "wrong".
    if not (CSV_DIR / "Apr_Entries.csv").exists():
        print(f"missing {CSV_DIR}: run engine/export_csv.py first")
        sys.exit(2)
    if a.selftest:
        sys.exit(selftest())
    if a.month == "may":
        # Imported here, not at the top: eval_may imports this module (TOTAL_LABELS, aggregate).
        import eval_may
        sys.exit(eval_may.run_may(Path(a.expected) if a.expected else eval_may.EXPECTED_PATH,
                                  Path(a.dir) if a.dir else eval_may.DEFAULT_DIR))
    for p in (a.entries, a.pnl):
        if not Path(p).exists():
            print(f"missing generated file: {p}\nrun the engine first (it writes April to portal/public/data/apr/)")
            sys.exit(2)
    sys.exit(1 if run(a.entries, a.pnl) else 0)


if __name__ == "__main__":
    main()
