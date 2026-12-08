// Jump to a place on the page: used by the status header, the action bar and the step bar's buttons. Scrolls
// smoothly and moves keyboard focus there too, so a keyboard or screen-reader user lands where the eye does.
// Browser-only (touches document); no React.

/** Scroll the element with this id into view and focus it, or `focusId` inside it when given (for example
 *  the name field of the sign-off form). The target needs tabIndex={-1} if it is not focusable itself. */
export function goTo(id: string, focusId?: string): void {
  const el = document.getElementById(id);
  if (!el) return;
  // Respect a reader who asked the system for less motion.
  const smooth = !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  el.scrollIntoView({ behavior: smooth ? "smooth" : "auto", block: focusId ? "center" : "start" });
  const target = (focusId ? document.getElementById(focusId) : null) ?? el;
  target.focus({ preventScroll: true });
}
