import { useRef, useState } from "react";
import { apiClient, type ApiClient } from "@/api/client";
import { usePersonalUpload } from "@/api/usePersonalUpload";
import { FOCUS_RING } from "@/lib/focus";
import {
  BROWSE_LABEL,
  DROP_ZONE_TEXT,
  UPLOADING_LABEL,
} from "@/lib/myDocuments";
import { UPLOAD_LIMITS_HINT } from "@/lib/uploads";
import { DuplicateDialog } from "./DuplicateDialog";
import { HiddenFileInput } from "./HiddenFileInput";

export function UploadDropzone({ client = apiClient }: { client?: ApiClient }) {
  const up = usePersonalUpload(client);
  const [over, setOver] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const browse = useRef<HTMLButtonElement>(null);

  return (
    <section
      aria-label="Upload a document"
      data-drag-over={over ? "" : undefined}
      onDragOver={(e) => {
        e.preventDefault();
        setOver(true);
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null))
          setOver(false);
      }}
      onDrop={(e) => {
        e.preventDefault();
        setOver(false);
        if (up.busy) return;
        const file = e.dataTransfer.files[0];
        if (file) up.upload(file);
      }}
      className={`flex flex-col items-center gap-3 rounded-[16px] border-2 border-dashed px-6 py-12 text-center ${
        over ? "border-primary bg-primary/5" : "border-input"
      }`}
    >
      <p className="text-[15px] leading-6 text-fg">
        {DROP_ZONE_TEXT}{" "}
        <button
          ref={browse}
          type="button"
          disabled={up.busy}
          onClick={() => input.current?.click()}
          className={`min-h-8 min-w-8 rounded-sm px-2 text-sm leading-5 font-medium text-primary underline disabled:opacity-40 pointer-coarse:min-h-11 ${FOCUS_RING}`}
        >
          {BROWSE_LABEL}
        </button>
      </p>
      <HiddenFileInput inputRef={input} onPick={up.upload} />
      <p className="text-[12.5px] leading-[18px] text-fg-muted">
        {UPLOAD_LIMITS_HINT}
      </p>
      {up.busy && (
        <p role="status" className="text-[12.5px] leading-[18px] text-fg-muted">
          {UPLOADING_LABEL}
        </p>
      )}
      {up.error !== null && (
        <p
          role="alert"
          className="text-[12.5px] leading-[18px] text-destructive"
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
          if (browse.current?.isConnected) {
            e.preventDefault();
            browse.current.focus();
          }
        }}
      />
    </section>
  );
}
