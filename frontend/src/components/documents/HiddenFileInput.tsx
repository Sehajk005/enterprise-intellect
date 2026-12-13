import type { Ref } from "react";
import { FILE_INPUT_LABEL } from "@/lib/myDocuments";
import { UPLOAD_ACCEPT } from "@/lib/uploads";

/** Visually hidden file input; opened by a visible button via `ref.current.click()`. */
export function HiddenFileInput({
  inputRef,
  onPick,
}: {
  inputRef: Ref<HTMLInputElement>;
  onPick: (file: File) => void;
}) {
  return (
    <input
      ref={inputRef}
      type="file"
      accept={UPLOAD_ACCEPT}
      aria-label={FILE_INPUT_LABEL}
      tabIndex={-1}
      className="hidden"
      onChange={(e) => {
        const file = e.target.files?.[0];
        // Reset so the same file can be picked again.
        e.target.value = "";
        if (file) onPick(file);
      }}
    />
  );
}
