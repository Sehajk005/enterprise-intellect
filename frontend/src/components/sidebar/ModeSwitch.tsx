import { NavLink } from "react-router";
import { cn } from "cn";
import { FOCUS_RING } from "@/lib/focus";

const LINK = cn(
  "flex h-8 items-center justify-center rounded-sm border border-transparent px-2 text-sm leading-5 font-medium transition-colors outline-none",
  FOCUS_RING,
);

const MODES = [
  { to: "/knowledge", label: "Knowledge", title: "Company Knowledge" },
  { to: "/documents", label: "My Docs", title: "My Documents" },
] as const;

export function ModeSwitch() {
  return (
    <div
      role="group"
      aria-label="Mode"
      className="grid grid-cols-2 gap-1 rounded-lg bg-subtle p-1"
    >
      {MODES.map((m) => (
        <NavLink
          key={m.to}
          to={m.to}
          title={m.title}
          className={({ isActive }) =>
            cn(
              LINK,
              isActive
                ? "border-border bg-surface text-fg"
                : "text-fg-muted hover:text-fg",
            )
          }
        >
          {m.label}
        </NavLink>
      ))}
    </div>
  );
}
