import type { ReactNode } from "react";
import { ThemeCycleButton } from "@/components/theme/ThemeCycleButton";

export const TAGLINE = "Answers from your company's documents, with sources.";

export function AuthCard({ children }: { children: ReactNode }) {
  return (
    <main className="relative flex min-h-dvh items-center justify-center bg-background px-4 py-8">
      <ThemeCycleButton className="absolute top-4 right-4" />
      <div className="w-full max-w-[400px] rounded-xl border border-border bg-card p-6 md:p-8">
        <header className="mb-6 flex flex-col gap-1">
          <h1 className="font-serif text-xl leading-7 font-semibold text-foreground">
            Enterprise Intellect
          </h1>
          <p className="text-[15px] leading-6 text-muted-foreground">
            {TAGLINE}
          </p>
        </header>
        {children}
      </div>
    </main>
  );
}
