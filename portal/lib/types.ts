// Shapes of the six JSON files the engine publishes per month (engine/run.py writes them; its header is the
// source of truth). The portal reads nothing else. Amounts are numbers with at most 2 decimals.
// Used by every lib/ module and component; no runtime code here.

/** One journal line of entries.json. read_by/tag say what read the row (null: nothing was read). */
export type Line = {
  entry: string;
  source_tab: string;
  source_id: string;
  date: string;
  description: string;
  account: number;
  account_name: string;
  debit: number | null;
  credit: number | null;
  decided_by: string;
  reason: string;
  question: string;
  ref: string | null;
  read_by: "model" | "alias" | null;
  tag: string | null;
};

/** The engine's label on a line: Decided By, Reason, Question (lib/changes.ts replaces it on a changed entry). */
export type LineLabel = { decided_by: string; reason: string; question: string };

/** A line after the accountant's changes. `was`: the line moved to another account; it holds the engine's
 *  account and label. `relabelled`: the line kept its account but sits in an entry the accountant changed;
 *  it holds the engine's label. A line has at most one of the two. */
export type ReviewedLine = Line & {
  key: string;
  was?: { account: number; account_name: string } & LineLabel;
  relabelled?: LineLabel;
};

/** pnl.json: account lines and totals, plus rows in the workbook's layout (headings have no amount). */
export type PnlRow = { label: string; account?: number; amount?: number };
export type Pnl = { lines: Record<string, number>; totals: Record<string, number>; rows: PnlRow[] };

/** review.json: what the accountant must look at. Extra fields depend on the kind (message_id, month, ...). */
export type ReviewItem = {
  source_id: string | null;
  kind: string;
  message: string;
  why?: string;
  month?: string;
  message_id?: string;
  quote?: string;
  asked_tag?: string;
  asked_account?: number | null;
  not_booked?: number;
};

export type ChartAccount = { account: number; name: string; type: string };

/** An Open Items row carried in (opening state). */
export type OpenItem = { ref: string; who: string; description: string; amount: number; months_left?: number };

export type Opening = {
  as_of: string;
  card_ending: string;
  open_bills: Record<string, OpenItem>;
  open_invoices: Record<string, OpenItem>;
  payouts_in_transit: Record<string, OpenItem>;
  accrued_electric: Record<string, OpenItem>;
  prepaids: Record<string, OpenItem>;
  loan: number;
  gift_cards: number;
  card: number;
  checking: number;
};

/** The closing state (what carries to next month), per-reference maps in currency units. */
export type Closing = {
  as_of: string;
  problems: string[];
  open_bills: Record<string, number>;
  open_invoices: Record<string, number>;
  payouts_in_transit: Record<string, number>;
  accrued_electric: Record<string, number>;
  prepaids: Record<string, number>;
  prepaid_months_left: Record<string, number>;
  loan: number;
  gift_cards: number;
  card: number;
  checking: number;
};

export type ReadingSummary = {
  by: "model" | "alias";
  tag: string;
  confidence: string;
  why?: string;
  alias?: string;
  question?: string;
  evidence?: { source: string; quote: string }[];
};

export type Close = {
  schema: number;
  month: string;
  period: { start: string; end: string };
  inputs: Record<string, number>;
  messages: { id: string; date: string; from: string; text: string }[];
  opening: Opening;
  closing: Closing;
  coverage: Record<string, string[]>;
  readings: Record<string, ReadingSummary>;
  quarantined: { id: string; source_tab: string; problems: string[] }[];
  chart: ChartAccount[];
  accounts: Record<string, number>;
  human_decided_by: string;
};

export type Stage = { name: string; status: string; ms: number; counts: Record<string, number>; error: string | null };

export type Run = {
  schema: number;
  run_id: string;
  month: string;
  read_mode: string;
  status: string;
  started_at: string;
  finished_at: string;
  duration_ms: number;
  git: { commit: string | null; dirty: boolean | null; dirty_paths?: string[] | null };
  stages: Stage[];
  coverage: Record<string, number>;
  model: { calls: number; input_tokens: number; output_tokens: number; cost_usd: number; retries: number; fallbacks: number };
  warnings: { message: string }[];
  errors: { message: string }[];
  checks: Record<string, { ok: boolean; problems: string[] }>;
};

/** One step of a row's decision trail (decisions.json); fields beyond these depend on the step. */
export type TrailStep = { seq: number; stage: string | null; step: string; [field: string]: unknown };
export type Decisions = Record<string, { coverage: { state: string; [k: string]: unknown } | null; trail: TrailStep[] }>;

/** Everything the portal shows for one month. */
export type MonthData = {
  month: string;
  run: Run;
  close: Close;
  entries: Line[];
  pnl: Pnl;
  review: ReviewItem[];
  decisions: Decisions;
};
