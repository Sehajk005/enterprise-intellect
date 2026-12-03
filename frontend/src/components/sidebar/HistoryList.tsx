export function HistoryList({ mode }: { mode: "knowledge" | "documents" }) {
  return (
    <section
      aria-label={
        mode === "knowledge" ? "Company Knowledge chats" : "My Documents chats"
      }
      className="flex-1 overflow-y-auto px-3"
    >
      <ul>
        <li className="px-2 py-2 text-[12.5px] leading-[18px] text-fg-muted">
          No chats yet
        </li>
      </ul>
    </section>
  );
}
