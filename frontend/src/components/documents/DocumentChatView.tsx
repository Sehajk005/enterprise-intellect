import { apiClient, type ApiClient } from "@/api/client";
import { useChat } from "@/api/useChat";
import { useDocument } from "@/api/useDocument";
import { ChatWindow } from "@/components/chat/ChatWindow";
import {
  chatDocumentStatus,
  DOCUMENT_DELETED_MESSAGE,
  documentInputLock,
  type ChatDocumentStatus,
} from "@/lib/myDocuments";
import { DocumentPanel } from "./DocumentPanel";

/** A My Documents chat beside its document panel; the composer follows the document status. */
export function DocumentChatView({
  chatId,
  client = apiClient,
}: {
  chatId: string;
  client?: ApiClient;
}) {
  const chat = useChat(chatId, client);
  const documentId = chat.data?.document_id ?? null;
  const doc = useDocument(documentId, client);
  let status: ChatDocumentStatus | null = null;
  if (chat.data !== undefined) {
    status =
      documentId === null
        ? "deleted"
        : (doc.data?.status ?? chatDocumentStatus(chat.data.document_status));
  }
  return (
    <div className="flex h-full min-h-0">
      <div className="flex min-w-0 flex-1 flex-col">
        <ChatWindow
          chatId={chatId}
          client={client}
          mode="upload"
          composerLock={documentInputLock(status)}
          readOnlyNotice={
            status === "deleted" ? DOCUMENT_DELETED_MESSAGE : null
          }
        />
      </div>
      {chat.data !== undefined && documentId !== null && (
        <DocumentPanel
          chatId={chatId}
          documentId={documentId}
          client={client}
        />
      )}
    </div>
  );
}
