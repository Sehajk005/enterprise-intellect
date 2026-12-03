import { useState, type Ref } from "react";
import { Eye, EyeOff } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export interface FormFieldProps {
  id: string;
  label: string;
  value: string;
  onChange(value: string): void;
  type?: "text" | "email" | "password";
  autoComplete?: string;
  autoCapitalize?: string;
  spellCheck?: boolean;
  error?: string;
  hint?: string;
  revealable?: boolean;
  inputRef?: Ref<HTMLInputElement>;
  disabled?: boolean;
}

export function FormField({
  id,
  label,
  value,
  onChange,
  type = "text",
  autoComplete,
  autoCapitalize,
  spellCheck,
  error,
  hint,
  revealable = false,
  inputRef,
  disabled,
}: FormFieldProps) {
  const [shown, setShown] = useState(false);
  const effectiveType = revealable && shown ? "text" : type;
  const msgId = `${id}-msg`;
  const message = error ?? hint;
  const toggleLabel = shown ? "Hide password" : "Show password";

  return (
    <div className="flex flex-col gap-2">
      <Label htmlFor={id}>{label}</Label>
      <div className="flex flex-col gap-1">
        <div className="relative">
          <Input
            id={id}
            ref={inputRef}
            type={effectiveType}
            value={value}
            onChange={(e) => onChange(e.target.value)}
            autoComplete={autoComplete}
            autoCapitalize={autoCapitalize}
            spellCheck={spellCheck}
            disabled={disabled}
            aria-invalid={!!error}
            aria-describedby={message ? msgId : undefined}
            className={`h-10 px-3 text-[15px] leading-6 pointer-coarse:h-11 ${revealable ? "pr-12" : ""}`}
          />
          {revealable && (
            <Button
              type="button"
              variant="ghost"
              size="icon"
              aria-label={toggleLabel}
              aria-pressed={shown}
              title={toggleLabel}
              onClick={() => setShown((s) => !s)}
              className="absolute inset-y-0 right-1 my-auto text-muted-foreground pointer-coarse:size-11"
            >
              {shown ? (
                <EyeOff size={18} strokeWidth={1.75} aria-hidden="true" />
              ) : (
                <Eye size={18} strokeWidth={1.75} aria-hidden="true" />
              )}
            </Button>
          )}
        </div>
        {message && (
          <p
            id={msgId}
            className={`text-[12.5px] leading-[18px] ${error ? "text-destructive" : "text-muted-foreground"}`}
          >
            {message}
          </p>
        )}
      </div>
    </div>
  );
}
