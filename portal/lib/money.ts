// Money helpers. All arithmetic in the portal is done in integer cents (as the engine does), so a sum of
// 2-decimal amounts never drifts (0.1 + 0.2 !== 0.3 in floats). Used by lib/pnl.ts, lib/review.ts, components.

/** An amount (number with at most 2 decimals, or null) -> integer cents. */
export function cents(x: number | null | undefined): number {
  return x == null ? 0 : Math.round(x * 100);
}

/** Integer cents -> an amount with 2 decimals (17565 -> 175.65). */
export function amount(c: number): number {
  return Math.round(c) / 100;
}

/** An amount -> "3,200.00"; negatives as "-1,470.06" (the workbook's P&L shows 4900 negative). */
export function fmt(x: number | null | undefined): string {
  const v = x ?? 0;
  const s = Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return v < 0 ? `-${s}` : s;
}

/** Sum of a list of amounts, through cents. */
export function sum(xs: (number | null | undefined)[]): number {
  return amount(xs.reduce<number>((t, x) => t + cents(x), 0));
}
