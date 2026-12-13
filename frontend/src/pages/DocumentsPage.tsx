import { useParams } from "react-router";
import type { ApiClient } from "@/api/client";
import { COLUMN } from "@/components/chat/layout";
import { DocumentChatView } from "@/components/documents/DocumentChatView";
import { UploadDropzone } from "@/components/documents/UploadDropzone";
import { EMPTY_DOCUMENTS_MESSAGE, MY_DOCUMENTS_TITLE } from "@/lib/myDocuments";

export function DocumentsPage({ client }: { client?: ApiClient } = {}) {
  const { chatId } = useParams();
  if (chatId) {
    return <DocumentChatView key={chatId} chatId={chatId} client={client} />;
  }
  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex h-14 shrink-0 items-center px-6">
        <h1 className="text-base leading-6 font-semibold text-fg">
          {MY_DOCUMENTS_TITLE}
        </h1>
      </header>
      <div className="flex min-h-0 flex-1 flex-col justify-center">
        <div className={`${COLUMN} flex flex-col gap-6 py-6`}>
          <p className="text-center text-[15px] leading-6 text-fg-muted">
            {EMPTY_DOCUMENTS_MESSAGE}
          </p>
          <UploadDropzone client={client} />
        </div>
      </div>
    </div>
  );
}
