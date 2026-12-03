import { NavLink } from "react-router";
import { FileText, LogOut, Ticket } from "lucide-react";
import { useAdminMode } from "@/auth/useAdminMode";
import { FOCUS_RING } from "@/lib/focus";
import { ICON_PROPS } from "@/lib/icons";

const ROW = `relative flex h-9 w-full items-center gap-2 rounded-lg px-2 text-sm leading-5 font-medium text-fg-muted outline-none hover:bg-subtle ${FOCUS_RING}`;

function rowClass({ isActive }: { isActive: boolean }) {
  return `${ROW} ${isActive ? "bg-subtle text-fg before:absolute before:inset-y-1 before:left-0 before:w-0.5 before:rounded-full before:bg-primary" : ""}`;
}

export function AdminNav() {
  const { exitAdminMode } = useAdminMode();
  return (
    <div
      role="group"
      aria-label="Admin"
      className="flex flex-1 flex-col gap-1 px-3 pb-3"
    >
      <NavLink to="/admin/documents" className={rowClass}>
        <FileText {...ICON_PROPS} />
        Documents
      </NavLink>
      <NavLink to="/admin/invites" className={rowClass}>
        <Ticket {...ICON_PROPS} />
        Invites
      </NavLink>
      <button
        type="button"
        onClick={exitAdminMode}
        className={`${ROW} mt-auto`}
      >
        <LogOut {...ICON_PROPS} />
        Exit Admin Mode
      </button>
    </div>
  );
}
