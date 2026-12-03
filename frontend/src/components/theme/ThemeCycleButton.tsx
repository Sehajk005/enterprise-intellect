import { Monitor, Moon, Sun } from "lucide-react";
import { Button } from "@/components/ui/button";
import { THEMES, useTheme, type Theme } from "@/lib/theme";

const LABEL: Record<Theme, string> = {
  light: "Light",
  dark: "Dark",
  system: "System",
};
const ICON = { light: Sun, dark: Moon, system: Monitor } as const;

/** Icon button for the login and signup pages: cycles Light, Dark, System. */
export function ThemeCycleButton({ className }: { className?: string }) {
  const { theme, setTheme } = useTheme();
  const Icon = ICON[theme];
  const label = `Theme: ${LABEL[theme]}`;
  return (
    <Button
      type="button"
      variant="ghost"
      size="icon"
      className={className}
      aria-label={label}
      title={label}
      onClick={() =>
        setTheme(THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length]!)
      }
    >
      <Icon className="size-[18px]" strokeWidth={1.75} aria-hidden="true" />
    </Button>
  );
}
