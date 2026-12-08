// Plain-language meanings of the words the portal uses, shown as tooltips (components/Tip.tsx) on badges,
// labels and key numbers, so a reviewer never has to guess what "Tag" or "Computation" means. One place, so
// every badge says the same thing. Keys are the exact labels the page shows (Decided By values from
// entries.json, the actor badges, and a few headings). Pure data; no runtime dependencies.

export const GLOSSARY: Record<string, string> = {
  // Who did a step (components/Badges.tsx WhoBadge).
  AI: "The model read a messy description or client message and picked a tag from a closed list. It never picks an account.",
  "Vendor list": "A known vendor, tagged by the vendor list in code. No model involved.",
  Code: "Done by code: matching, firm rules, corrections, dates and all the math.",
  You: "Your decision at review.",
  // Decided By on a line (entries.json decided_by), in precedence order: corrections, rules, tag default, Ask Client.
  Correction: "A correction the firm made after an earlier close (C-xx in rules.json). Corrections beat firm rules.",
  Rule: "A firm rule decided the account (R-xx in rules.json), or the line settles an open bill, invoice or payout.",
  Tag: "No rule or correction applied, so the tag's default account was used (tag_defaults in rules.json).",
  Computation: "Code computed the amounts: splits, loan interest, proration, month-end estimates.",
  "Ask Client": "Nothing says what this is. Parked in 1900 Ask Client with a written question until the client answers.",
  Accountant: "You moved this line to another account at review.",
  // Words in headings and numbers.
  "Dr / Cr": "Debit and credit. Every entry's debits equal its credits.",
  Deferred: "Belongs to a later month (by ship date, service period or received date), so it is booked then, not now.",
  "Net income": "Income minus cost of goods sold and expenses, from the entries on this page, including your changes.",
  Checks: "The engine's integrity checks: every row accounted for, no double booking, every entry balances, the P&L ties to the entries. A run that fails one is never published.",
  "Client message": "What the owner or staff told the firm this month. The AI reads it as evidence about a row; it never overrides a firm rule. A message that asks for something a rule does not allow comes to you.",
  "Review items": "Rows the engine would not settle alone: unclear rows, client requests that conflict with a rule, items that belong to another month, and possible duplicates.",
};
