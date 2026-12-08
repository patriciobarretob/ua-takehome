// A small tooltip: wraps a word or badge and shows a short explanation on hover or keyboard focus. Used for
// the glossary (lib/glossary.ts) and for detail that would otherwise crowd the page. Plain CSS (.tip in
// app/globals.css), no library. The text stays in the DOM, hidden, and is linked with aria-describedby, so
// screen readers read it as the element's description.

import { useId, type ReactNode } from "react";
import { GLOSSARY } from "@/lib/glossary";

/** A tooltip around children. focusable: whether it takes a Tab stop; off for badges repeated in long lists
 *  (74 booked rows), where a Tab stop each would make the keyboard path useless; they still show on hover. */
export function Tip({ text, children, focusable = true, className }: {
  text: string;
  children: ReactNode;
  focusable?: boolean;
  className?: string;
}) {
  const id = useId();
  return (
    <span className={`tip${className ? ` ${className}` : ""}`} tabIndex={focusable ? 0 : undefined} aria-describedby={id}>
      {children}
      <span role="tooltip" id={id} className="tip-text">{text}</span>
    </span>
  );
}

/** A glossary term with its meaning as a tooltip and a dotted underline; the plain word when the glossary
 *  has no entry for it. `term` is the glossary key; children, when given, is the text shown instead. */
export function Term({ term, children }: { term: string; children?: ReactNode }) {
  const text = GLOSSARY[term];
  if (!text) return <>{children ?? term}</>;
  return <Tip text={text} className="term">{children ?? term}</Tip>;
}
