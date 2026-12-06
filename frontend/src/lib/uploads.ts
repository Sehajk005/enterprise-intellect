/** Upload limits shared by the admin and (later) personal upload forms. */
export const MAX_UPLOAD_MB = 10; // same as the backend MAX_UPLOAD_MB default
export const MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024;
export const ALLOWED_UPLOAD_EXTENSIONS = [".pdf", ".docx", ".txt"] as const;
export const UPLOAD_ACCEPT =
  ".pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain";
export const UNSUPPORTED_FILE_MESSAGE =
  "Only PDF, DOCX and TXT files up to 10 MB are supported.";
export const UPLOAD_LIMITS_HINT = "PDF, DOCX or TXT, up to 10 MB.";
export const FILE_REQUIRED_MESSAGE = "Choose a file";
export const CATEGORY_REQUIRED_MESSAGE = "Choose a category";

/**
 * null when the file may be sent; otherwise the message to show.
 * Checks the extension (the browser type is unreliable) and the size; never reads contents.
 */
export function checkUploadFile(
  file: Pick<File, "name" | "size">,
): string | null {
  const name = file.name.toLowerCase();
  const okType = ALLOWED_UPLOAD_EXTENSIONS.some((ext) => name.endsWith(ext));
  if (!okType || file.size > MAX_UPLOAD_BYTES || file.size === 0) {
    return UNSUPPORTED_FILE_MESSAGE;
  }
  return null;
}
