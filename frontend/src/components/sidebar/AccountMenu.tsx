import { useRef, useState } from "react";
import {
  ChevronsUpDown,
  Loader2,
  LogOut,
  Monitor,
  Moon,
  Shield,
  Sun,
} from "lucide-react";
import { useAdminMode } from "@/auth/useAdminMode";
import { useAuth } from "@/auth/useAuth";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { FOCUS_RING } from "@/lib/focus";
import { useTheme, type Theme } from "@/lib/theme";

const ICON_SIZE = "size-[18px]";
const ICON_PROPS = { strokeWidth: 1.75, "aria-hidden": true } as const;

const OPTIONS: Array<{ value: Theme; label: string; Icon: typeof Sun }> = [
  { value: "light", label: "Light", Icon: Sun },
  { value: "dark", label: "Dark", Icon: Moon },
  { value: "system", label: "System", Icon: Monitor },
];

export function AccountMenu() {
  const { user, logout } = useAuth();
  const { theme, setTheme } = useTheme();
  const { enterAdminMode } = useAdminMode();
  const [pending, setPending] = useState(false);
  const running = useRef(false);

  const run = async () => {
    if (running.current) return;
    running.current = true;
    setPending(true);
    try {
      await logout();
    } finally {
      running.current = false;
      setPending(false);
    }
  };

  const email = user?.email ?? "";

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        data-account-menu-trigger=""
        className={`flex h-12 w-full items-center gap-2 rounded-lg px-2 text-sm leading-5 font-medium text-fg outline-none hover:bg-subtle data-[state=open]:bg-subtle ${FOCUS_RING}`}
      >
        <span
          aria-hidden="true"
          className="flex size-8 shrink-0 items-center justify-center rounded-full border border-border bg-surface text-sm font-medium text-fg"
        >
          {email.charAt(0).toUpperCase()}
        </span>
        <span className="min-w-0 flex-1 truncate text-left">{email}</span>
        <ChevronsUpDown
          {...ICON_PROPS}
          className={`${ICON_SIZE} shrink-0 text-fg-muted`}
        />
      </DropdownMenuTrigger>
      <DropdownMenuContent
        side="top"
        align="start"
        className="rounded-lg border border-border bg-popover p-1 shadow-(--shadow-overlay) ring-0"
      >
        <DropdownMenuLabel className="px-2 py-1 text-[12.5px] leading-[18px] font-normal text-fg-muted">
          Theme
        </DropdownMenuLabel>
        <DropdownMenuRadioGroup
          value={theme}
          onValueChange={(v) => setTheme(v as Theme)}
          className="grid grid-cols-3 gap-1 rounded-lg bg-subtle p-1"
        >
          {OPTIONS.map(({ value, label, Icon }) => (
            <DropdownMenuRadioItem
              key={value}
              value={value}
              className="flex min-h-8 flex-col items-center gap-1 rounded-sm border border-transparent px-2 py-2 pl-2 text-sm leading-5 font-medium text-fg-muted data-[state=checked]:border-border data-[state=checked]:bg-surface data-[state=checked]:text-fg [&>span:first-child]:hidden"
            >
              <Icon {...ICON_PROPS} className={ICON_SIZE} />
              {label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator className="my-1 bg-border" />
        {user?.role === "admin" && (
          <DropdownMenuItem
            className="h-9 gap-2 rounded-sm px-2 text-sm leading-5 font-medium text-fg"
            onSelect={() => enterAdminMode()}
          >
            <Shield {...ICON_PROPS} className={ICON_SIZE} />
            Admin Mode
          </DropdownMenuItem>
        )}
        <DropdownMenuItem
          disabled={pending}
          className="h-9 gap-2 rounded-sm px-2 text-sm leading-5 font-medium text-fg"
          onSelect={(e) => {
            e.preventDefault();
            void run();
          }}
        >
          {pending ? (
            <Loader2
              {...ICON_PROPS}
              className={`${ICON_SIZE} animate-spin motion-reduce:animate-none`}
            />
          ) : (
            <LogOut {...ICON_PROPS} className={ICON_SIZE} />
          )}
          {pending ? "Logging out…" : "Log out"}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
