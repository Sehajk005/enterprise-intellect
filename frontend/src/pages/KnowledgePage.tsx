import { useParams } from "react-router";
import type { ApiClient } from "@/api/client";
import { ChatWindow } from "@/components/chat/ChatWindow";

export function KnowledgePage({ client }: { client?: ApiClient } = {}) {
  const { chatId } = useParams();
  if (chatId) {
    return <ChatWindow key={chatId} chatId={chatId} client={client} />;
  }
  return (
    <div className="p-6">
      <h1 className="text-xl leading-7 font-semibold text-fg">
        Company Knowledge
      </h1>
    </div>
  );
}
