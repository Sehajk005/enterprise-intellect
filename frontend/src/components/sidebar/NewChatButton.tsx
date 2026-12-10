import { useState } from "react";
import { Loader2, Plus } from "lucide-react";
import { useNavigate } from "react-router";
import { apiClient, type ApiClient } from "@/api/client";
import { useCreateChat } from "@/api/useChats";
import { chatErrorMessage } from "@/lib/chatHistory";
import { FOCUS_RING } from "@/lib/focus";
import { ICON_PROPS } from "@/lib/icons";

export function NewChatButton({ client = apiClient }: { client?: ApiClient }) {
  const create = useCreateChat(client);
  const navigate = useNavigate();
  const [error, setError] = useState<string | null>(null);

  function onClick() {
    if (create.isPending) return;
    setError(null);
    create.mutate(undefined, {
      onSuccess: (chat) => navigate(`/knowledge/${chat.id}`),
      onError: (err) => setError(chatErrorMessage(err)),
    });
  }

  return (
    <div>
      <button
        type="button"
        data-new-chat=""
        disabled={create.isPending}
        aria-busy={create.isPending ? "true" : undefined}
        onClick={onClick}
        className={`flex h-9 w-full items-center gap-2 rounded-[10px] border border-border bg-surface px-3 text-sm leading-5 font-medium text-fg hover:bg-subtle disabled:opacity-40 pointer-coarse:h-11 ${FOCUS_RING}`}
      >
        {create.isPending ? (
          <Loader2
            {...ICON_PROPS}
            className="animate-spin motion-reduce:animate-none"
          />
        ) : (
          <Plus {...ICON_PROPS} />
        )}
        New chat
      </button>
      {error !== null && (
        <p
          role="alert"
          className="mt-1 px-2 text-[12.5px] leading-[18px] text-destructive"
        >
          {error}
        </p>
      )}
    </div>
  );
}
