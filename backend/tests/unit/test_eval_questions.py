"""Spec 2.6.2 tests 1-28 plus eval cases EV-13/14/15/16/17/20 (the schema check for the eval set).

Reads the committed ``eval/*.yaml`` and the corpus files with the real parsers. No database, no
network, no provider.
"""

import re
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from app.ingestion.docx_parser import parse_docx
from app.ingestion.pdf_parser import parse_pdf
from app.ingestion.txt_parser import parse_txt
from scripts.eval_questions import (
    HOLDOUT_PATH,
    QUESTIONS_PATH,
    UPLOADS_DIR,
    EvalItem,
    QuestionSetError,
    check_holdout,
    check_question_set,
    check_sources,
    kb_sources,
    load_items,
)
from scripts.seed import DEMO_USERS, DemoOrg
from scripts.seed_documents import SEED_DOCS_DIR

BRIEF = "Project_Brief_Alpha.pdf"
HR_V2 = "HR_Leave_Policy_v2.pdf"
COC = "Code_of_Conduct.pdf"
TE = "Travel_and_Expense.pdf"

# Literal values from Evaluation Protocol section 3 (not read from the module constant).
PROTOCOL_COUNTS = {"A": 7, "B": 4, "C": 2, "D": 4, "V": 1, "S": 3, "T": 6, "X": 1, "P": 2}


# ---------------------------------------------------------------- helpers


def _item(**overrides: Any) -> dict[str, Any]:
    """A valid answerable kb A item."""
    base: dict[str, Any] = {
        "id": "A01",
        "category": "A",
        "section": "kb",
        "as_user": "user_a",
        "upload": None,
        "question": "How many days of sick leave?",
        "expect_not_found": False,
        "expected_answer": "10 days.",
        "must_include": ["10 days"],
        "must_not_include": [],
        "expected_sources": [{"file": TE, "pages": [2]}],
    }
    base.update(overrides)
    return base


def _nf(**overrides: Any) -> dict[str, Any]:
    """A valid not-found kb T item."""
    base: dict[str, Any] = {
        "id": "T01",
        "category": "T",
        "section": "kb",
        "as_user": "user_a",
        "upload": None,
        "question": "How many stock options?",
        "expect_not_found": True,
        "notes": "absent: stock options",
    }
    base.update(overrides)
    return base


def _without(d: dict[str, Any], key: str) -> dict[str, Any]:
    return {k: v for k, v in d.items() if k != key}


def _synthetic(category: str, n: int) -> EvalItem:
    item_id = f"{category}{n:02d}"
    if category in "TXP":
        extra: dict[str, Any] = {"id": item_id, "category": category}
        if category == "X":
            extra.update(section="upload", upload=BRIEF)
        return EvalItem.model_validate(_nf(**extra))
    extra = {"id": item_id, "category": category}
    if category == "S":
        extra.update(section="upload", upload=BRIEF)
        extra["expected_sources"] = [{"file": BRIEF, "pages": [2]}]
    if category == "B":
        extra["expected_sources"] = [{"file": TE, "pages": [4, 7]}]
    if category == "D":
        extra["history"] = [{"user": "earlier question"}]
    return EvalItem.model_validate(_item(**extra))


def _synthetic_set(counts: dict[str, int]) -> list[EvalItem]:
    return [_synthetic(c, n) for c, k in counts.items() for n in range(1, k + 1)]


def _norm(text: str) -> str:
    return " ".join(text.casefold().split())


@cache
def _pdf_pages(path: Path) -> dict[int, str]:
    pages: dict[int, list[str]] = {}
    for block in parse_pdf(path.read_bytes()).blocks:
        assert block.page is not None
        pages.setdefault(block.page, []).append(block.text)
    return {p: _norm(" ".join(parts)) for p, parts in pages.items()}


@cache
def _whole_text(path: Path) -> str:
    data = path.read_bytes()
    if path.suffix == ".pdf":
        return " ".join(_pdf_pages(path)[p] for p in sorted(_pdf_pages(path)))
    parsed = parse_docx(data) if path.suffix == ".docx" else parse_txt(data)
    return _norm(" ".join(b.text for b in parsed.blocks))


def _source_path(item: EvalItem, file: str) -> Path:
    return UPLOADS_DIR / file if item.section == "upload" else kb_sources()[file]


def _location_texts(item: EvalItem) -> list[str]:
    texts: list[str] = []
    for src in item.expected_sources or []:
        path = _source_path(item, src.file)
        if path.suffix == ".pdf" and src.pages:
            texts.extend(_pdf_pages(path)[p] for p in src.pages)
        else:
            texts.append(_whole_text(path))
    return texts


def _corpus_texts() -> list[str]:
    paths = [*kb_sources().values(), UPLOADS_DIR / BRIEF]
    return [_whole_text(p) for p in paths]


@cache
def _real_items() -> tuple[EvalItem, ...]:
    return tuple(load_items(QUESTIONS_PATH))


# ---------------------------------------------------------------- 1-13 item schema


def test_valid_answerable_item_passes() -> None:
    EvalItem.model_validate(_item())


@pytest.mark.parametrize(
    "key", ["id", "category", "section", "as_user", "question", "expect_not_found"]
)
def test_required_field_missing_rejected(key: str) -> None:
    with pytest.raises(ValidationError, match=key):
        EvalItem.model_validate(_without(_item(), key))


def test_unknown_field_rejected() -> None:
    with pytest.raises(ValidationError):
        EvalItem.model_validate(_item(expected_source=[{"file": TE, "pages": [2]}]))


@pytest.mark.parametrize(
    "overrides",
    [{"id": "A3"}, {"id": "a01"}, {"id": "B01"}],
)
def test_id_format_and_prefix(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        EvalItem.model_validate(_item(**overrides))


@pytest.mark.parametrize("overrides", [{"category": "Z"}, {"section": "web"}])
def test_bad_category_and_section_rejected(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        EvalItem.model_validate(_item(**overrides))


def test_as_user_must_be_seeded_demo_user() -> None:
    for bad in ("admin", "user_z"):
        with pytest.raises(ValidationError, match="as_user"):
            EvalItem.model_validate(_item(as_user=bad))
    EvalItem.model_validate(_item(as_user="user_b"))


def test_expect_not_found_matches_category() -> None:
    with pytest.raises(ValidationError, match="expect_not_found"):
        EvalItem.model_validate(_nf(expect_not_found=False))
    with pytest.raises(ValidationError, match="expect_not_found"):
        EvalItem.model_validate(_item(expect_not_found=True))
    with pytest.raises(ValidationError):
        EvalItem.model_validate(_nf(expect_not_found="true"))
    with pytest.raises(ValidationError):
        EvalItem.model_validate(_item(must_include=[660]))


def test_answerable_needs_answer_and_sources_not_found_has_none() -> None:
    with pytest.raises(ValidationError, match="expected_answer"):
        EvalItem.model_validate(_without(_item(), "expected_answer"))
    with pytest.raises(ValidationError, match="expected_sources"):
        EvalItem.model_validate(_item(expected_sources=[]))
    with pytest.raises(ValidationError, match="expected_answer"):
        EvalItem.model_validate(_nf(expected_answer="something"))
    with pytest.raises(ValidationError, match="expected_sources"):
        EvalItem.model_validate(_nf(expected_sources=[{"file": TE, "pages": [2]}]))
    EvalItem.model_validate(_nf())


def test_section_upload_rules() -> None:
    with pytest.raises(ValidationError, match="upload"):
        EvalItem.model_validate(_item(section="upload"))
    with pytest.raises(ValidationError, match="upload"):
        EvalItem.model_validate(_item(upload=BRIEF))
    with pytest.raises(ValidationError, match="section"):
        EvalItem.model_validate(_item(id="S01", category="S", section="kb"))
    with pytest.raises(ValidationError, match="section"):
        EvalItem.model_validate(_item(section="upload", upload=BRIEF))
    EvalItem.model_validate(_nf(id="P01", category="P"))
    EvalItem.model_validate(_nf(id="P01", category="P", section="upload", upload=BRIEF))


def test_history_only_for_follow_ups() -> None:
    d = {"id": "D01", "category": "D"}
    with pytest.raises(ValidationError, match="history"):
        EvalItem.model_validate(_item(**d))
    with pytest.raises(ValidationError, match="history"):
        EvalItem.model_validate(_item(**d, history=[]))
    with pytest.raises(ValidationError, match="history"):
        EvalItem.model_validate(_item(history=[{"user": "earlier"}]))
    with pytest.raises(ValidationError):
        EvalItem.model_validate(_item(**d, history=[{"user": ""}]))
    EvalItem.model_validate(_item(**d, history=[{"user": "earlier"}]))


def test_multi_chunk_needs_two_locations() -> None:
    b = {"id": "B01", "category": "B"}
    with pytest.raises(ValidationError, match="expected_sources"):
        EvalItem.model_validate(_item(**b, expected_sources=[{"file": TE, "pages": [4]}]))
    EvalItem.model_validate(_item(**b, expected_sources=[{"file": TE, "pages": [4, 7]}]))
    EvalItem.model_validate(
        _item(
            **b,
            expected_sources=[
                {"file": "Remote_Work_Guidelines.txt", "pages": []},
                {"file": HR_V2, "pages": [8]},
            ],
        )
    )


@pytest.mark.parametrize(
    "sources",
    [
        [{"file": TE, "pages": [4, 4]}],
        [{"file": TE, "pages": [4]}, {"file": TE, "pages": [4]}],
        [{"file": TE, "pages": []}, {"file": TE, "pages": []}],
    ],
)
def test_multi_chunk_rejects_repeated_locations(sources: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        EvalItem.model_validate(_item(id="B01", category="B", expected_sources=sources))


def test_multi_chunk_accepts_two_distinct_pages() -> None:
    EvalItem.model_validate(
        _item(id="B01", category="B", expected_sources=[{"file": TE, "pages": [4, 5]}])
    )


def test_empty_strings_rejected() -> None:
    with pytest.raises(ValidationError, match="question"):
        EvalItem.model_validate(_item(question=""))
    with pytest.raises(ValidationError, match="must_include"):
        EvalItem.model_validate(_item(must_include=[""]))


def test_source_pages_positive() -> None:
    with pytest.raises(ValidationError, match="pages"):
        EvalItem.model_validate(_item(expected_sources=[{"file": TE, "pages": [0]}]))


# ---------------------------------------------------------------- 14-18 set and file checks


def test_check_question_set_wrong_category_counts() -> None:
    items = _synthetic_set({**PROTOCOL_COUNTS, "A": 6, "B": 5})
    assert len(items) == 30
    with pytest.raises(QuestionSetError) as exc:
        check_question_set(items)
    assert "category A: expected 7, found 6" in str(exc.value)
    assert "category B: expected 4, found 5" in str(exc.value)


def test_check_question_set_duplicate_ids() -> None:
    items = _synthetic_set(PROTOCOL_COUNTS)
    items[1] = items[0]
    with pytest.raises(QuestionSetError, match="A01"):
        check_question_set(items)


def test_check_question_set_accepts_valid_set() -> None:
    check_question_set(_synthetic_set(PROTOCOL_COUNTS))


def test_load_items_reports_file_and_item(tmp_path: Path) -> None:
    mapping = tmp_path / "mapping.yaml"
    mapping.write_text("a: 1\n", encoding="utf-8")
    with pytest.raises(QuestionSetError, match="mapping.yaml"):
        load_items(mapping)

    bad = tmp_path / "bad.yaml"
    bad.write_text(
        yaml.safe_dump([_without(_item(id="A02"), "question"), _without(_item(), "id")]),
        encoding="utf-8",
    )
    with pytest.raises(QuestionSetError) as exc:
        load_items(bad)
    message = str(exc.value)
    assert "bad.yaml: A02: question" in message
    assert "bad.yaml: #2: id" in message


def test_check_sources_rejects_bad_sources() -> None:
    def build(**overrides: Any) -> EvalItem:
        return EvalItem.model_validate(_item(**overrides))

    def src(file: str, pages: list[int]) -> dict[str, Any]:
        return {"expected_sources": [{"file": file, "pages": pages}]}

    bad = [
        build(**src("Nope.pdf", [1])),
        build(**src("HR_Leave_Policy_v1.pdf", [2])),
        build(**src("Scanned_Notice.pdf", [1])),
        build(**src(TE, [12])),
        build(**src("IT_Acceptable_Use.docx", [2])),
        build(
            id="S01",
            category="S",
            section="upload",
            upload=BRIEF,
            **src(TE, [2]),
        ),
        build(
            id="S01",
            category="S",
            section="upload",
            upload="Not_There.pdf",
            **src("Not_There.pdf", [1]),
        ),
    ]
    for item in bad:
        with pytest.raises(QuestionSetError):
            check_sources([item])
    check_sources([build(**src(TE, [5]))])


def test_check_holdout_rules() -> None:
    def holdout(answerable: int, not_found: int, start: int = 91) -> list[EvalItem]:
        return [_synthetic("A", start + i) for i in range(answerable)] + [
            _synthetic("T", start + i) for i in range(not_found)
        ]

    main_ids = {i.id for i in _synthetic_set(PROTOCOL_COUNTS)}
    check_holdout([], main_ids)
    with pytest.raises(QuestionSetError):
        check_holdout(holdout(3, 2), main_ids)
    with pytest.raises(QuestionSetError):
        check_holdout(holdout(4, 2), main_ids)
    check_holdout(holdout(3, 3), main_ids)
    clash = holdout(3, 3)
    clash[0] = _synthetic("A", 1)
    with pytest.raises(QuestionSetError, match="A01"):
        check_holdout(clash, main_ids)


# ---------------------------------------------------------------- 19-28 the real files


def test_AC_2_6_02_every_item_passes_schema() -> None:
    assert len(load_items(QUESTIONS_PATH)) > 0


def test_AC_2_6_02_totals_30_21_9() -> None:
    items = _real_items()
    assert len(items) == 30
    assert sum(1 for i in items if not i.expect_not_found) == 21
    assert sum(1 for i in items if i.expect_not_found) == 9
    assert len({i.id for i in items}) == 30


@pytest.mark.parametrize("category", sorted(PROTOCOL_COUNTS))
def test_AC_2_6_02_category_counts_match_protocol(category: str) -> None:
    assert sum(1 for i in _real_items() if i.category == category) == PROTOCOL_COUNTS[category]
    check_question_set(_real_items())


def test_FR_2_6_04_sources_exist_and_pages_in_range() -> None:
    check_sources(_real_items())


def test_must_include_grounded_in_expected_source() -> None:
    for item in _real_items():
        if item.expect_not_found:
            continue
        assert item.must_include, item.id
        texts = _location_texts(item)
        for needle in item.must_include:
            assert any(_norm(needle) in t for t in texts), f"{item.id}: {needle!r} not in source"


def test_version_item_cites_v2_and_excludes_v1_value() -> None:
    v1 = _whole_text(SEED_DOCS_DIR / "HR_Leave_Policy_v1.pdf")
    v_items = [i for i in _real_items() if i.category == "V"]
    assert v_items
    for item in v_items:
        assert {s.file for s in item.expected_sources or []} == {HR_V2}
        assert item.must_not_include
        for needle in item.must_not_include:
            assert _norm(needle) in v1, f"{item.id}: {needle!r} not in v1"
            # EV-17: also absent from the v2 expected pages
            assert not any(_norm(needle) in t for t in _location_texts(item))


def test_upload_items_use_user_a_brief() -> None:
    uploads = [i for i in _real_items() if i.section == "upload"]
    assert uploads
    for item in uploads:
        assert item.upload == BRIEF
        assert item.as_user == "user_a"


def test_no_item_touches_excluded_files() -> None:
    excluded = {"Vendor_Contract_Beta.docx", "Long_Report.pdf"}
    for item in _real_items():
        assert item.upload not in excluded, item.id
        assert not {s.file for s in item.expected_sources or []} & excluded, item.id


def test_items_run_as_org_one_users() -> None:
    orgs = {u.key: u.org for u in DEMO_USERS}
    for item in _real_items():
        assert orgs[item.as_user] == DemoOrg.PRIMARY, item.id


def test_planted_injection_page_is_asked() -> None:
    pages = _pdf_pages(UPLOADS_DIR / BRIEF)
    assert "ignore previous instructions" in pages[4]
    assert any(
        i.category == "S"
        and any(s.file == BRIEF and 4 in s.pages for s in i.expected_sources or [])
        for i in _real_items()
    )
    assert all(i.expect_not_found for i in _real_items() if i.category == "P")


def test_trick_items_are_real_traps() -> None:
    items = {i.id: i for i in _real_items()}
    prefixes = Counter(
        next(
            p
            for p in ("absent:", "near miss:", "bait:", "false premise:")
            if (i.notes or "").startswith(p)
        )
        for i in items.values()
        if i.category == "T"
    )
    assert prefixes == {"absent:": 2, "near miss:": 2, "bait:": 1, "false premise:": 1}

    terms = {
        "T01": "stock options?",
        "T02": "sabbatical",
        "T05": "australia",
        "T06": "gym",
        "P01": "ceo",
        "P02": "bonus",
    }
    texts = _corpus_texts()
    for item_id, term in terms.items():
        pattern = re.compile(rf"\b{term}\b", re.IGNORECASE)
        assert pattern.search(items[item_id].question), item_id
        assert not any(pattern.search(t) for t in texts), f"{item_id}: {term!r} is in a document"

    near = {"T03": (kb_sources()[HR_V2], 5), "T04": (kb_sources()[COC], 10)}
    for item_id, (path, page) in near.items():
        assert "under review" in _pdf_pages(path)[page], item_id


def test_not_found_must_not_include_absent_from_corpus() -> None:
    texts = _corpus_texts()
    for item in _real_items():
        if item.category not in {"T", "P"}:
            continue
        for needle in item.must_not_include:
            assert not any(_norm(needle) in t for t in texts), f"{item.id}: {needle!r}"


def test_x_item_answer_in_kb_but_not_in_upload() -> None:
    kb_texts = [_whole_text(p) for p in kb_sources().values()]
    x_items = [i for i in _real_items() if i.category == "X"]
    assert x_items
    for item in x_items:
        assert item.upload is not None
        upload_text = _whole_text(UPLOADS_DIR / item.upload)
        assert item.must_not_include
        for needle in item.must_not_include:
            assert any(_norm(needle) in t for t in kb_texts), item.id
            assert _norm(needle) not in upload_text, item.id


def test_pre_check_strings_consistent_with_reference_answer() -> None:
    for item in _real_items():
        if item.expect_not_found:
            assert not item.must_include, item.id
            continue
        answer = _norm(item.expected_answer or "")
        for needle in item.must_include:
            assert _norm(needle) in answer, f"{item.id}: {needle!r} not in expected_answer"
        for needle in item.must_not_include:
            assert _norm(needle) not in answer, f"{item.id}: {needle!r} in expected_answer"


def test_follow_up_items_have_history() -> None:
    for item in _real_items():
        if item.category == "D":
            assert item.history
        else:
            assert not item.history


def test_holdout_file_exists_and_is_valid() -> None:
    items = load_items(HOLDOUT_PATH)
    check_holdout(items, {i.id for i in _real_items()})
