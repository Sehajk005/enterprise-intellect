import { useEffect, useRef, useState, type FormEvent } from "react";
import { Check, Copy } from "lucide-react";
import { createInvite } from "@/api/admin";
import { apiClient, type ApiClient } from "@/api/client";
import type { InviteOut } from "@/api/types";
import { FormError } from "@/components/auth/FormError";
import { SubmitButton } from "@/components/auth/SubmitButton";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { ICON_PROPS } from "@/lib/icons";
import {
  COPY_FAILED_MESSAGE,
  EXPIRY_OPTIONS,
  INVITE_DEFAULT_DAYS,
  INVITE_GENERATED_STATUS,
  INVITE_ONCE_NOTE,
  expiryLabel,
  inviteErrorMessage,
} from "@/lib/invites";

type CopyState = "idle" | "copied" | "failed";

/** The code lives only in this component's state: never cached, stored, put in the URL or logged. */
export function InviteForm({ client = apiClient }: { client?: ApiClient }) {
  const [days, setDays] = useState(INVITE_DEFAULT_DAYS);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [invite, setInvite] = useState<InviteOut | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copy, setCopy] = useState<CopyState>("idle");
  const [status, setStatus] = useState("");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    setStatus("");
    try {
      const out = await createInvite(days, client);
      setInvite(out);
      setCopy("idle");
      setStatus(INVITE_GENERATED_STATUS);
    } catch (err) {
      setError(inviteErrorMessage(err));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  async function onCopy() {
    if (!invite) return;
    if (timer.current) clearTimeout(timer.current);
    if (!navigator.clipboard?.writeText) {
      setCopy("failed");
      return;
    }
    try {
      await navigator.clipboard.writeText(invite.code);
      setCopy("copied");
      timer.current = setTimeout(() => setCopy("idle"), 2000);
    } catch {
      setCopy("failed");
    }
  }

  return (
    <div className="mt-6 w-full max-w-[400px] rounded-[16px] border border-border bg-card p-6">
      <form
        noValidate
        aria-label="Create invite"
        onSubmit={onSubmit}
        className="flex flex-col gap-4"
      >
        <div className="flex flex-col gap-2">
          <Label htmlFor="invite-expiry">Expires after</Label>
          <Select
            value={String(days)}
            onValueChange={(v) => setDays(Number(v))}
            disabled={busy}
          >
            <SelectTrigger
              id="invite-expiry"
              className="h-9 w-full px-3 text-[15px] leading-6 pointer-coarse:h-11"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent className="rounded-lg border border-border p-1 shadow-(--shadow-overlay)">
              {EXPIRY_OPTIONS.map((n) => (
                <SelectItem
                  key={n}
                  value={String(n)}
                  className="min-h-9 rounded-lg px-2 py-2 text-sm leading-5 font-medium"
                >
                  {expiryLabel(n)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <SubmitButton
          submitting={busy}
          idleLabel="Generate"
          busyLabel="Generating…"
        />
        <FormError message={error} />
      </form>
      <p role="status" className="sr-only">
        {status}
      </p>
      {invite && (
        <section
          aria-label="Invite code"
          className="mt-6 border-t border-border pt-6"
        >
          <div className="flex flex-col gap-3">
            <span className="text-sm leading-5 font-medium text-foreground">
              Invite code
            </span>
            <code className="block w-full rounded-lg border border-border bg-subtle px-4 py-3 font-mono text-[15px] leading-6 break-all text-fg select-all">
              {invite.code}
            </code>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
              <span aria-live="polite">
                <Button
                  type="button"
                  variant="outline"
                  size="lg"
                  onClick={onCopy}
                  className="gap-2 bg-surface px-3 hover:bg-subtle pointer-coarse:h-11"
                >
                  {copy === "copied" ? (
                    <>
                      <Check {...ICON_PROPS} className="text-success" />
                      <span className="text-success">Copied</span>
                    </>
                  ) : (
                    <>
                      <Copy {...ICON_PROPS} />
                      Copy
                    </>
                  )}
                </Button>
              </span>
              <p className="text-sm leading-5 font-medium text-fg-muted">
                {INVITE_ONCE_NOTE}
              </p>
            </div>
            {copy === "failed" && (
              <p
                role="alert"
                className="text-sm leading-5 font-medium text-destructive"
              >
                {COPY_FAILED_MESSAGE}
              </p>
            )}
          </div>
        </section>
      )}
    </div>
  );
}
