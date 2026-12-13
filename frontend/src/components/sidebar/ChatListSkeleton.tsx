import { LOADING_CHATS_MESSAGE } from "@/lib/chatHistory";

const SKELETON_ROWS = [0, 1, 2, 3, 4];

export function ChatListSkeleton() {
  return (
    <>
      <span role="status" className="sr-only">
        {LOADING_CHATS_MESSAGE}
      </span>
      <div aria-hidden="true" className="space-y-1">
        {SKELETON_ROWS.map((i) => (
          <div
            key={i}
            data-skeleton-row=""
            className="h-9 w-full animate-pulse rounded-[10px] bg-subtle motion-reduce:animate-none"
          />
        ))}
      </div>
    </>
  );
}
