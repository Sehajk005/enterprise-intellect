import { describe, expect, it } from "vitest";
import {
  MAX_UPLOAD_BYTES,
  UNSUPPORTED_FILE_MESSAGE,
  checkUploadFile,
} from "./uploads";

const SENTENCE = "Only PDF, DOCX and TXT files up to 10 MB are supported.";

describe("checkUploadFile", () => {
  it("L1 AC-2.5-02 accepts PDF, DOCX and TXT in any letter case up to exactly 10 MB", () => {
    expect(checkUploadFile({ name: "a.pdf", size: 1 })).toBeNull();
    expect(checkUploadFile({ name: "B.DOCX", size: 500 })).toBeNull();
    expect(checkUploadFile({ name: "c.Txt", size: 10485760 })).toBeNull();
  });

  it("L2 AC-2.5-02 rejects other types by extension, ignoring the browser type", () => {
    for (const name of ["x.doc", "x.png", "x.pdf.exe", "notes.md", "README"]) {
      expect(checkUploadFile({ name, size: 10 })).toBe(SENTENCE);
    }
    const lying = new File(["x"], "x.png", { type: "application/pdf" });
    expect(checkUploadFile(lying)).toBe(SENTENCE);
    expect(UNSUPPORTED_FILE_MESSAGE).toBe(SENTENCE);
  });

  it("L3 Error row: rejects files over 10 MB and empty files", () => {
    expect(checkUploadFile({ name: "a.pdf", size: 10485761 })).toBe(SENTENCE);
    expect(checkUploadFile({ name: "a.txt", size: 0 })).toBe(SENTENCE);
    expect(MAX_UPLOAD_BYTES).toBe(10485760);
  });
});
