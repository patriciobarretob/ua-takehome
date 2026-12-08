// The only page: the portal (components/Portal.tsx, a client component that fetches the month's JSON).

import Portal from "@/components/Portal";

/** "/": renders the portal; the static export prerenders its loading state. */
export default function Page() {
  return <Portal />;
}
