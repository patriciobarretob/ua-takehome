// Display helpers for dates, times and words. Pure; used by the components. (Money formatting is in
// lib/money.ts.)

const MONTH_NAMES = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];

/** "2026-05-31" -> "May 31". */
export function shortDate(iso: string): string {
  const [, m, d] = iso.split("-").map(Number);
  return `${MONTH_NAMES[m - 1]?.slice(0, 3) ?? "?"} ${d}`;
}

/** An ISO timestamp in the reader's local time: "Dec 8, 2026, 4:48 AM". */
export function when(ts: string): string {
  return new Date(ts).toLocaleString("en-US", { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
}

/** The name of the month after a date: "2026-05-31" -> "June" (what the closing balances carry to). */
export function nextMonthName(iso: string): string {
  return MONTH_NAMES[Number(iso.slice(5, 7)) % 12];
}

/** "2026-06" -> "June 2026". */
export function monthLabel(ym: string): string {
  return `${MONTH_NAMES[Number(ym.slice(5, 7)) - 1] ?? ym} ${ym.slice(0, 4)}`;
}

/** A count with its noun: (1, "group") -> "1 group", (2, "group") -> "2 groups"; irregular plurals are
 *  passed: (3, "entry", "entries"). */
export function count(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** A tag from the closed vocabulary as words: "coffee_purchase" -> "coffee purchase". */
export function words(tag: string | null | undefined): string {
  return (tag ?? "").replace(/_/g, " ");
}
