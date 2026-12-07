"""Unit tests for the rule-based heading helper (spec 2.2.2)."""

import time

import pytest

from app.ingestion.headings import HEADING_MAX_CHARS, is_heading_line


@pytest.mark.parametrize(
    "line",
    [
        "1. Purpose",
        "3.2 Contractor leave",
        "3.2. Contractor leave",
        "10.4.1 Notes",
        "HR LEAVE POLICY",
        "SCOPE",
        "ANNUAL LEAVE 2026",
        "ALLOWED USES:",
        "Chapter 1: Pune hub",
        "Chapter 12",
        "Section 3.2 – Contractor leave",
        "Part 2 - Scope",
        "Section 4. Notice periods",
        "Chapter 20: Kochi hub",
    ],
)
def test_FR_2_2_02_heading_rule_positive(line: str) -> None:
    assert is_heading_line(line) is True


@pytest.mark.parametrize(
    "line",
    [
        "",
        "Employees get 14 days of casual leave per year.",
        "14 days of casual leave per year",
        "2026 Leave Calendar",
        "this line is short and lowercase",
        "Page 2 of 9",
        "INR",
        "2026",
        "1. Submit the form to HR.",
        "NOTE, SEE BELOW,",
        "POLICY;",
        "Section 3 of the contract applies",
        "Part 2 of the form",
        "section 3: notes",
        "Chapter IV: Notes",
        "Chapter one: Intro",
        "See Chapter 1: Pune hub",
        "Section 3.",
        "Annual Operations Report",
        "Chapter 1: " + "x" * 80,
        "कर्मचारियों को हर साल छुट्टी मिलती है।",
        "员工每年享有十四天带薪年假",
        "सभी कर्मचारी HRMS पोर्टल पर आवेदन करें",
        "员工请登录HRMS系统查看CTC",
    ],
)
def test_FR_2_2_02_heading_rule_negative(line: str) -> None:
    assert is_heading_line(line) is False


@pytest.mark.parametrize("line", ["3.14159265358979323846264338327950288", "1." + "1" * 77 + "x"])
def test_heading_rule_is_linear_on_digit_runs(line: str) -> None:
    start = time.perf_counter()
    assert is_heading_line(line) is False
    assert time.perf_counter() - start < 0.1


def test_FR_2_2_02_heading_length_boundary() -> None:
    assert HEADING_MAX_CHARS == 80
    assert is_heading_line("A" * 80) is True
    assert is_heading_line("A" * 81) is False
