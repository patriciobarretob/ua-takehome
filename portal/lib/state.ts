// The review state's reducer: every edit the accountant makes goes through reduce(), so the rules about
// what an edit does live in one pure function (tested by lib/state.test.ts) instead of in the components.
// Used by components/Portal.tsx with useReducer; the state is saved to localStorage by lib/storage.ts.

import type { Changes } from "./changes";
import type { Resolution, ReviewState } from "./review";

/** One edit. lineKeys on resolve/unresolve: every line of the item's source, so the resolution decides
 *  those lines as a whole (approve and wait put them back to what the engine booked). resolveMany: the same
 *  resolution for several items at once (the "Approve all routine" button); each item still gets its own
 *  resolution, exactly as if it had been resolved on its own card, so each has its own line in the
 *  workbook's Sign-off tab and its own Undo. */
export type Act =
  | { type: "resolve"; key: string; resolution: Resolution; lineKeys: string[]; changes: Changes }
  | { type: "resolveMany"; items: { key: string; lineKeys: string[] }[]; resolution: Resolution }
  | { type: "unresolve"; key: string; lineKeys: string[] }
  | { type: "change"; lineKey: string; account: number; note: string }
  | { type: "unchange"; lineKey: string }
  | { type: "signoff"; name: string; at: string }
  | { type: "reopen" };

/** changes without the given line keys. */
function without(changes: Changes, keys: string[]): Changes {
  const out = { ...changes };
  for (const k of keys) delete out[k];
  return out;
}

/** The state after one edit. A signed-off month is locked: every edit but reopen is ignored, so nothing
 *  can move under a signature. A sign-off needs a name (the component also requires every item resolved). */
export function reduce(state: ReviewState, act: Act): ReviewState {
  if (state.signoff && act.type !== "reopen") return state;
  switch (act.type) {
    case "resolve":
      return {
        ...state,
        resolutions: { ...state.resolutions, [act.key]: act.resolution },
        changes: { ...without(state.changes, act.lineKeys), ...act.changes },
      };
    case "resolveMany":
      return act.items.reduce(
        (s, it) => reduce(s, { type: "resolve", key: it.key, resolution: { ...act.resolution }, lineKeys: it.lineKeys, changes: {} }),
        state,
      );
    case "unresolve": {
      const resolutions = { ...state.resolutions };
      delete resolutions[act.key];
      return { ...state, resolutions, changes: without(state.changes, act.lineKeys) };
    }
    case "change":
      return { ...state, changes: { ...state.changes, [act.lineKey]: { account: act.account, note: act.note.trim() } } };
    case "unchange":
      return { ...state, changes: without(state.changes, [act.lineKey]) };
    case "signoff":
      return act.name.trim() ? { ...state, signoff: { name: act.name.trim(), at: act.at } } : state;
    case "reopen":
      return { ...state, signoff: null };
  }
}
