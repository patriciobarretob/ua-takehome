// The account picker and the small form that changes one line's account (section 2). The note is required:
// it becomes the line's Reason ("Changed at sign-off from 6250 Office Supplies: <note>"). Amounts are never
// editable, so entries stay balanced (lib/changes.ts).

import { useState } from "react";
import type { ChartAccount } from "@/lib/types";

/** A select of accounts grouped by Chart of Accounts type. */
export function AccountSelect({ value, accounts, onChange, label }: {
  value: number;
  accounts: ChartAccount[];
  onChange: (account: number) => void;
  label: string;
}) {
  const types = [...new Set(accounts.map((a) => a.type))];
  return (
    <select aria-label={label} value={value} onChange={(e) => onChange(Number(e.target.value))}>
      {types.map((t) => (
        <optgroup key={t} label={t}>
          {accounts.filter((a) => a.type === t).map((a) => (
            <option key={a.account} value={a.account}>{a.account} {a.name}</option>
          ))}
        </optgroup>
      ))}
    </select>
  );
}

/** Pick a new account and say why; Save only when the account differs and there is a note. */
export function ChangeForm({ current, accounts, onSave, onCancel }: {
  current: number;
  accounts: ChartAccount[];
  onSave: (account: number, note: string) => void;
  onCancel: () => void;
}) {
  const [account, setAccount] = useState(current);
  const [note, setNote] = useState("");
  const ready = account !== current && note.trim() !== "";
  return (
    <form
      className="change-form"
      onSubmit={(e) => {
        e.preventDefault();
        if (ready) onSave(account, note.trim());
      }}
    >
      <AccountSelect value={account} accounts={accounts} onChange={setAccount} label="New account" />
      <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Why? This becomes the Reason" aria-label="Note" />
      <button type="submit" className="primary" disabled={!ready}>Save</button>
      <button type="button" onClick={onCancel}>Cancel</button>
    </form>
  );
}
