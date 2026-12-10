import { Outlet } from "react-router";
import type { ApiClient } from "@/api/client";
import { Sidebar } from "@/components/sidebar/Sidebar";
import { FOCUS_RING } from "@/lib/focus";

export function AppLayout({ client }: { client?: ApiClient }) {
  return (
    <div className="flex h-dvh bg-background">
      <a
        href="#main"
        className={`sr-only rounded-lg border border-border bg-surface px-4 py-2 text-sm font-medium text-fg focus:not-sr-only focus:absolute focus:top-4 focus:left-4 focus:z-50 focus:shadow-(--shadow-overlay) ${FOCUS_RING}`}
      >
        Skip to chat
      </a>
      <Sidebar client={client} />
      <main
        id="main"
        tabIndex={-1}
        className="min-w-0 flex-1 overflow-y-auto outline-none"
      >
        <Outlet />
      </main>
    </div>
  );
}
