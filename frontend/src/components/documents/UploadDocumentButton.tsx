import { useRef } from "react";
import { Loader2, Upload } from "lucide-react";
import { apiClient, type ApiClient } from "@/api/client";
import { usePersonalUpload } from "@/api/usePersonalUpload";
import { FOCUS_RING } from "@/lib/focus";
import { ICON_PROPS } from "@/lib/icons";
import { UPLOAD_DOCUMENT_LABEL, UPLOADING_LABEL } from "@/lib/myDocuments";
import { DuplicateDialog } from "./DuplicateDialog";
import { HiddenFileInput } from "./HiddenFileInput";

export function UploadDocumentButton({
  client = apiClient,
}: {
  client?: ApiClient;
}) {
  const up = usePersonalUpload(client);
  const input = useRef<HTMLInputElement>(null);
  const button = useRef<HTMLButtonElement>(null);

  return (
    <div>
      <button
        ref={button}
        type="button"
        data-upload-document=""
        disabled={up.busy}
        aria-busy={up.busy ? "true" : undefined}
        onClick={() => input.current?.click()}
        className={`flex h-9 w-full items-center gap-2 rounded-[10px] border border-border bg-surface px-3 text-sm leading-5 font-medium text-fg hover:bg-subtle disabled:opacity-40 pointer-coarse:h-11 ${FOCUS_RING}`}
      >
        {up.busy ? (
          <Loader2
            {...ICON_PROPS}
            className="animate-spin motion-reduce:animate-none"
          />
        ) : (
          <Upload {...ICON_PROPS} />
        )}
        {up.busy ? UPLOADING_LABEL : UPLOAD_DOCUMENT_LABEL}
      </button>
      <HiddenFileInput inputRef={input} onPick={up.upload} />
      {up.error !== null && (
        <p
          role="alert"
          className="mt-1 px-2 text-[12.5px] leading-[18px] text-destructive"
        >
          {up.error}
        </p>
      )}
      <DuplicateDialog
        conflict={up.conflict}
        message={up.dialogMessage}
        busy={up.busy}
        onResolve={up.resolve}
        onCancel={up.cancel}
        onCloseAutoFocus={(e) => {
          if (button.current?.isConnected) {
            e.preventDefault();
            button.current.focus();
          }
        }}
      />
    </div>
  );
}
