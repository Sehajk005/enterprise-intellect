import { useLocation } from "react-router";
import type { ApiClient } from "@/api/client";
import { AccountMenu } from "./AccountMenu";
import { AdminNav } from "./AdminNav";
import { HistoryList } from "./HistoryList";
import { ModeSwitch } from "./ModeSwitch";
import { NewChatButton } from "./NewChatButton";
import { UploadDocumentButton } from "@/components/documents/UploadDocumentButton";

export function Sidebar({ client }: { client?: ApiClient }) {
  const { pathname } = useLocation();
  const mode = pathname.startsWith("/documents") ? "documents" : "knowledge";
  return (
    <nav
      aria-label="Sidebar"
      className="flex h-full w-[272px] shrink-0 flex-col border-r border-border bg-sidebar"
    >
      <div className="flex flex-col gap-2 p-3">
        {mode === "knowledge" && !pathname.startsWith("/admin") && (
          <NewChatButton client={client} />
        )}
        {mode === "documents" && !pathname.startsWith("/admin") && (
          <UploadDocumentButton client={client} />
        )}
        <ModeSwitch />
      </div>
      {pathname.startsWith("/admin") ? (
        <AdminNav />
      ) : (
        <HistoryList mode={mode} client={client} />
      )}
      <div className="border-t border-border p-3">
        <AccountMenu />
      </div>
    </nav>
  );
}
