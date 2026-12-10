import { describe, expect, it } from "vitest";
import {
  citationDetails,
  citationLabel,
  moreLabel,
  splitCitations,
} from "./citations";

const PDF = {
  filename: "HR_Leave_Policy_v2.pdf",
  page: 4,
  section: "Annual leave",
};
const TXT = {
  filename: "Remote_Work_Guidelines.txt",
  page: null,
  section: "Eligibility",
};

describe("citations helpers", () => {
  it("AC-3.4-03 citationLabel: file · page · section", () => {
    expect(citationLabel(PDF)).toBe(
      "HR_Leave_Policy_v2.pdf · p. 4 · Annual leave",
    );
  });

  it("AC-3.4-03 edge: null page (TXT) gives file · section only", () => {
    const label = citationLabel(TXT);
    expect(label).toBe("Remote_Work_Guidelines.txt · Eligibility");
    expect(label).not.toContain("p.");
  });

  it("citationLabel and citationDetails with missing parts", () => {
    expect(
      citationLabel({ filename: "Benefits.pdf", page: 2, section: null }),
    ).toBe("Benefits.pdf · p. 2");
    expect(
      citationLabel({ filename: "Notes.txt", page: null, section: null }),
    ).toBe("Notes.txt");
    expect(
      citationLabel({ filename: "Notes.txt", page: null, section: "   " }),
    ).toBe("Notes.txt");
    expect(
      citationLabel({ filename: "A.pdf", page: 1, section: "  Leave  " }),
    ).toBe("A.pdf · p. 1 · Leave");
    expect(citationDetails(TXT)).toEqual([
      { term: "File", value: "Remote_Work_Guidelines.txt" },
      { term: "Section", value: "Eligibility" },
    ]);
    expect(citationDetails(PDF)).toEqual([
      { term: "File", value: "HR_Leave_Policy_v2.pdf" },
      { term: "Page", value: "4" },
      { term: "Section", value: "Annual leave" },
    ]);
  });

  it("splitCitations and moreLabel follow up to 4, then +N more", () => {
    const six = [1, 2, 3, 4, 5, 6];
    expect(splitCitations(six, false)).toEqual({
      visible: [1, 2, 3, 4],
      hidden: 2,
    });
    expect(moreLabel(2)).toBe("+2 more");
    expect(splitCitations(six, true)).toEqual({ visible: six, hidden: 0 });
    expect(splitCitations([1, 2, 3, 4], false)).toEqual({
      visible: [1, 2, 3, 4],
      hidden: 0,
    });
    expect(splitCitations([], false)).toEqual({ visible: [], hidden: 0 });
  });
});
