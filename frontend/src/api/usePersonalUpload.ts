import { useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router";
import type { DuplicateChoice } from "@/components/documents/DuplicateDialog";
import { parseDuplicateConflict } from "@/lib/duplicates";
import { uploadErrorMessage } from "@/lib/myDocuments";
import { checkUploadFile } from "@/lib/uploads";
import { apiClient, type ApiClient } from "./client";
import { isApiError } from "./errors";
import { uploadPersonalDocument } from "./documents";
import type { DuplicateConflict, PersonalUploadInput } from "./types";
import { chatKey } from "./useChat";
import { chatsKey } from "./useChats";

export function usePersonalUpload(client: ApiClient = apiClient) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const mutation = useMutation({
    mutationFn: (input: PersonalUploadInput) =>
      uploadPersonalDocument(input, client),
  });
  const running = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<{
    file: File;
    conflict: DuplicateConflict;
  } | null>(null);
  const [dialogMessage, setDialogMessage] = useState<string | null>(null);

  async function run(input: PersonalUploadInput) {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    try {
      const doc = await mutation.mutateAsync(input);
      setPending(null);
      setDialogMessage(null);
      void queryClient.invalidateQueries({ queryKey: chatsKey("upload") });
      if (doc.chat_id !== null) {
        void queryClient.invalidateQueries({ queryKey: chatKey(doc.chat_id) });
        navigate(`/documents/${doc.chat_id}`);
      }
    } catch (err) {
      const dup = parseDuplicateConflict(err);
      if (dup) {
        setPending({ file: input.file, conflict: dup });
        setDialogMessage(
          input.onConflict && isApiError(err) ? err.message : null,
        );
        setError(null);
      } else if (pending !== null) {
        setDialogMessage(uploadErrorMessage(err));
      } else {
        setError(uploadErrorMessage(err));
      }
    } finally {
      running.current = false;
      setBusy(false);
    }
  }

  return {
    busy,
    error,
    conflict: pending?.conflict ?? null,
    dialogMessage,
    upload(file: File) {
      if (running.current) return;
      setError(null);
      const message = checkUploadFile(file);
      if (message !== null) {
        setError(message);
        return;
      }
      void run({ file });
    },
    resolve(choice: DuplicateChoice) {
      if (pending === null) return;
      void run({
        file: pending.file,
        onConflict: choice.action,
        newFilename:
          choice.action === "keep_both" ? choice.newFilename : undefined,
      });
    },
    cancel() {
      if (running.current) return;
      setPending(null);
      setDialogMessage(null);
    },
  };
}
