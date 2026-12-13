import { useMatch } from "react-router";
import { apiClient, type ApiClient } from "@/api/client";
import { useDocumentChats } from "@/api/useChats";
import { Button } from "@/components/ui/button";
import {
  chatErrorMessage,
  groupChatsByDate,
  NO_CHATS_MESSAGE,
} from "@/lib/chatHistory";
import { ChatListSkeleton } from "./ChatListSkeleton";
import { DocumentHistoryRow } from "./DocumentHistoryRow";

const CAPTION = "text-[12.5px] leading-[18px]";

export function DocumentHistory({
  client = apiClient,
}: {
  client?: ApiClient;
}) {
  const chats = useDocumentChats(client);
  const activeId = useMatch("/documents/:chatId")?.params.chatId;

  let body;
  if (chats.isPending) {
    body = <ChatListSkeleton />;
  } else if (chats.isError) {
    body = (
      <div className="px-2 py-2">
        <p role="alert" className={`${CAPTION} text-destructive`}>
          {chatErrorMessage(chats.error)}
        </p>
        <Button
          type="button"
          variant="outline"
          size="lg"
          onClick={() => void chats.refetch()}
          className="mt-2 rounded-[10px] bg-surface px-3 text-fg hover:bg-subtle"
        >
          Try again
        </Button>
      </div>
    );
  } else if (chats.data.length === 0) {
    body = (
      <ul>
        <li className={`px-2 py-2 ${CAPTION} text-fg-muted`}>
          {NO_CHATS_MESSAGE}
        </li>
      </ul>
    );
  } else {
    body = groupChatsByDate(chats.data, new Date()).map((group, i) => (
      <section
        key={group.label}
        aria-label={group.label}
        className={i === 0 ? "" : "mt-3"}
      >
        <h3 className={`px-2 py-1 ${CAPTION} font-normal text-fg-muted`}>
          {group.label}
        </h3>
        <ul className="space-y-1">
          {group.chats.map((chat) => (
            <DocumentHistoryRow
              key={chat.id}
              chat={chat}
              active={chat.id === activeId}
            />
          ))}
        </ul>
      </section>
    ));
  }

  return (
    <section
      aria-label="My Documents chats"
      aria-busy={chats.isPending ? "true" : undefined}
      className="flex-1 overflow-y-auto px-3 pt-1 pb-3"
    >
      {body}
    </section>
  );
}
