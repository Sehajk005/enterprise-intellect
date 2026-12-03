import { useLocation } from "react-router";
import { AccountMenu } from "./AccountMenu";
import { AdminNav } from "./AdminNav";
import { HistoryList } from "./HistoryList";
import { ModeSwitch } from "./ModeSwitch";

export function Sidebar() {
  const { pathname } = useLocation();
  const mode = pathname.startsWith("/documents") ? "documents" : "knowledge";
  return (
    <nav
      aria-label="Sidebar"
      className="flex h-full w-[272px] shrink-0 flex-col border-r border-border bg-sidebar"
    >
      <div className="p-3">
        <ModeSwitch />
      </div>
      {pathname.startsWith("/admin") ? (
        <AdminNav />
      ) : (
        <HistoryList mode={mode} />
      )}
      <div className="border-t border-border p-3">
        <AccountMenu />
      </div>
    </nav>
  );
}
