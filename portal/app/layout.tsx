// Root layout: the HTML shell, the page title and the global stylesheet. System fonts only, so the static
// site makes no network requests beyond its own JSON.

import type { Metadata } from "next";
import type { ReactNode } from "react";
import { CLIENT, FIRM } from "@/lib/config";
import "./globals.css";

export const metadata: Metadata = {
  title: `${CLIENT}: month-end close`,
  description: `${FIRM} reviews and signs off ${CLIENT}'s month-end books.`,
};

/** The <html> shell around the page.
 *  suppressHydrationWarning: browser extensions (autofill helpers, LanguageTool) add their own attributes to
 *  <html> before React hydrates, which React reports as a server/client mismatch. This ignores attribute
 *  differences on this one element only, one level deep: a real mismatch anywhere in the page still warns. */
export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body>{children}</body>
    </html>
  );
}
