// Review state in the browser (localStorage), saved as the accountant works, so closing the tab loses
// nothing. Keyed by month and run id: a new engine run of the month starts a fresh review, because review
// item and line keys belong to one run. The signed workbook (Phase 8) becomes the lasting record.

import { EMPTY_STATE, type ReviewState } from "./review";

/** The part of localStorage used here, so tests can pass a fake. */
export type Store = Pick<Storage, "getItem" | "setItem">;

export function storageKey(month: string, runId: string): string {
  return `tidewell-close:${month}:${runId}`;
}

/** The saved state, or an empty one (nothing saved, storage unavailable, or unreadable). */
export function loadState(key: string, store: Store | null = browserStore()): ReviewState {
  try {
    const raw = store?.getItem(key);
    return raw ? { ...EMPTY_STATE, ...(JSON.parse(raw) as ReviewState) } : EMPTY_STATE;
  } catch {
    return EMPTY_STATE;
  }
}

/** Save the state; a full or blocked storage is ignored (the page keeps working, unsaved). */
export function saveState(key: string, state: ReviewState, store: Store | null = browserStore()): void {
  try {
    store?.setItem(key, JSON.stringify(state));
  } catch {
    /* storage full or disabled: keep going */
  }
}

/** window.localStorage when running in a browser, else null (static build, tests). */
function browserStore(): Store | null {
  return typeof window !== "undefined" && window.localStorage ? window.localStorage : null;
}
