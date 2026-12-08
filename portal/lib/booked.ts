// The Booked list's logic (components/Booked.tsx): journal lines grouped into entries, entries grouped by
// where they came from (bank, card, store payouts, wholesale invoices, bills, month end), who decided each
// entry in one word for the filters, and a plain-text search. Pure; tested by lib/booked.test.ts.

import { sum } from "./money";
import type { ReviewedLine } from "./types";

/** One journal entry: its id and its lines, in file order. */
export type Entry = { id: string; lines: ReviewedLine[] };

/** Lines grouped into entries, in file order (entries.json lists an entry's lines together). */
export function groupEntries(lines: ReviewedLine[]): Entry[] {
  const out: Entry[] = [];
  const at = new Map<string, Entry>();
  for (const ln of lines) {
    let e = at.get(ln.entry);
    if (!e) {
      e = { id: ln.entry, lines: [] };
      at.set(ln.entry, e);
      out.push(e);
    }
    e.lines.push(ln);
  }
  return out;
}

/** The entry's amount: the sum of its debits (equal to its credits, since every entry balances). */
export function entryAmount(e: Entry): number {
  return sum(e.lines.map((l) => l.debit));
}

/** Source groups in the order a bookkeeper works through a month: cash first, then documents, then the
 *  month-end entries that have no source row. The key is the source tab without its month ("May Bank" and
 *  "Apr Bank" are both Bank), so a prior month's row booked now (W-1050 from Apr Wholesale Invoices) sits
 *  with this month's of the same kind. */
const GROUPS: [key: string, label: string][] = [
  ["Bank", "Bank"],
  ["Card", "Card"],
  ["Store Payouts", "Store payouts"],
  ["Wholesale Invoices", "Wholesale invoices"],
  ["Bills", "Bills"],
  ["Month end", "Month end"],
];

/** A source tab's group key: the tab name without a leading three-letter month ("May Bills" -> "Bills"). */
export function groupKey(tab: string): string {
  return tab.replace(/^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) /, "");
}

export type SourceGroup = { key: string; label: string; entries: Entry[]; total: number };

/** Entries by source group, in GROUPS order; a tab not in GROUPS gets its own group at the end, so no entry
 *  is ever dropped. Empty groups are left out. */
export function bySource(entries: Entry[]): SourceGroup[] {
  const map = new Map<string, Entry[]>();
  for (const e of entries) {
    const k = groupKey(e.lines[0].source_tab);
    map.set(k, [...(map.get(k) ?? []), e]);
  }
  const known = GROUPS.map(([k]) => k);
  const keys = [...known.filter((k) => map.has(k)), ...[...map.keys()].filter((k) => !known.includes(k))];
  return keys.map((k) => {
    const list = map.get(k)!;
    return { key: k, label: GROUPS.find(([g]) => g === k)?.[1] ?? k, entries: list, total: sum(list.map(entryAmount)) };
  });
}

/** Who read an entry's row: the model, the vendor list in code, or nobody (code alone decided it, from a
 *  matched document, a rule on the bank text, or the math). Exactly one per entry, so the three counts add up
 *  to the whole month. */
export type Reader = "ai" | "alias" | "code";

export function reader(e: Entry): Reader {
  if (e.lines.some((l) => l.read_by === "model")) return "ai";
  if (e.lines.some((l) => l.read_by === "alias")) return "alias";
  return "code";
}

/** The filter chips: the month, the three readers (they split it), and two overlays a reviewer looks for:
 *  what still sits in Ask Client, and what the reviewer changed. */
export type FilterId = "all" | Reader | "ask" | "you";

/** Whether an entry passes a filter. askClient: the Ask Client account (close.json accounts.ask_client). */
export function passes(e: Entry, f: FilterId, askClient: number): boolean {
  if (f === "all") return true;
  if (f === "ask") return e.lines.some((l) => l.account === askClient);
  if (f === "you") return e.lines.some((l) => l.was);
  return reader(e) === f;
}

/** Whether an entry matches a search: every word of the query must appear in its source id, entry id,
 *  description, an account number or name, the tag the reader gave, or its amount (typed with or without the
 *  thousands comma). Case is ignored. An empty query matches everything. */
export function matches(e: Entry, query: string): boolean {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const amt = entryAmount(e);
  const hay = [
    e.id, e.lines[0].source_id, e.lines[0].description, e.lines[0].source_tab,
    ...e.lines.flatMap((l) => [String(l.account), l.account_name, l.tag ?? "", l.decided_by]),
    amt.toFixed(2), amt.toLocaleString("en-US", { minimumFractionDigits: 2 }),
  ].join(" ").toLowerCase().replace(/_/g, " ");
  return words.every((w) => hay.includes(w));
}
