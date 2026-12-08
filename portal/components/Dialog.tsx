// A modal built on the native <dialog> element: used for the run details ("How this was made"), and later
// the entry drawer and the bulk-approve confirmation. The browser gives focus trapping, Esc to close and the
// backdrop for free, so there is no library. side="right" shows it as a drawer from the right edge.

import { useEffect, useRef, type ReactNode } from "react";

/** A modal shown while `open`; onClose runs on Esc, the close button, or a click on the backdrop. */
export function Dialog({ open, onClose, title, side = "center", children }: {
  open: boolean;
  onClose: () => void;
  title: string;
  side?: "center" | "right";
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);

  // Keep the element in step with `open`: showModal() is what makes it modal (backdrop, focus trap).
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    if (!open && d.open) d.close();
  }, [open]);

  return (
    <dialog
      ref={ref}
      className={`dialog dialog-${side}`}
      aria-label={title}
      onClose={onClose}
      // A click whose target is the <dialog> itself landed on the backdrop, outside the content box.
      onClick={(e) => { if (e.target === ref.current) onClose(); }}
    >
      <div className="dialog-in">
        <header className="dialog-head">
          <h2>{title}</h2>
          <button type="button" onClick={onClose} aria-label="Close">✕</button>
        </header>
        {open ? children : null}
      </div>
    </dialog>
  );
}
