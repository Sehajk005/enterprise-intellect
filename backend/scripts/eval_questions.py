"""Schema check for the evaluation question set (Evaluation Protocol sections 3 and 4).

``load_items`` validates every item of a YAML file, ``check_question_set`` the totals and the
category counts, ``check_sources`` the cited files and pages against the real corpus and
``check_holdout`` the holdout file. Pure file reads: no database, no network.
"""

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Final, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    model_validator,
)
from pypdf import PdfReader

from scripts.seed import DEMO_USERS
from scripts.seed_documents import SEED_DOCS_DIR, SEED_MANIFEST

BACKEND_DIR: Final = Path(__file__).resolve().parents[1]
EVAL_DIR: Final = BACKEND_DIR / "eval"
QUESTIONS_PATH: Final = EVAL_DIR / "questions.yaml"
HOLDOUT_PATH: Final = EVAL_DIR / "holdout.yaml"
UPLOADS_DIR: Final = EVAL_DIR / "uploads"

Category = Literal["A", "B", "C", "D", "V", "S", "T", "X", "P"]
Section = Literal["kb", "upload"]

NOT_FOUND_CATEGORIES: Final = frozenset({"T", "X", "P"})
UPLOAD_CATEGORIES: Final = frozenset({"S", "X"})
KB_CATEGORIES: Final = frozenset({"A", "B", "C", "D", "V"})
CATEGORY_COUNTS: Final = {"A": 7, "B": 4, "C": 2, "D": 4, "V": 1, "S": 3, "T": 6, "X": 1, "P": 2}
TOTAL: Final = 30
ANSWERABLE: Final = 21
NOT_FOUND: Final = 9
HOLDOUT_SIZE: Final = 6
HOLDOUT_ANSWERABLE: Final = 3
HOLDOUT_NOT_FOUND: Final = 3
SEEDED_USERS: Final = frozenset(u.key for u in DEMO_USERS)

NonEmpty = Annotated[StrictStr, Field(min_length=1)]


class QuestionSetError(Exception):
    """Newline-joined problems, each ``<file>: <item id or #index>: <problem>``."""


def kb_sources() -> dict[str, Path]:
    """Cited file name -> file on disk for the documents that remain in the KB after seeding."""
    replaced = {d.replaces for d in SEED_MANIFEST if d.replaces}
    return {
        d.name: SEED_DOCS_DIR / d.path
        for d in SEED_MANIFEST
        if d.expected_error is None and d.path not in replaced
    }


class HistoryTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user: NonEmpty


class ExpectedSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: NonEmpty
    pages: list[Annotated[StrictInt, Field(ge=1)]]

    @model_validator(mode="after")
    def _unique_pages(self) -> "ExpectedSource":
        if len(set(self.pages)) != len(self.pages):
            raise ValueError("pages: must not repeat a page")
        return self


class EvalItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[StrictStr, Field(pattern=r"^[A-Z][0-9]{2}$")]
    category: Category
    section: Section
    as_user: StrictStr
    upload: StrictStr | None = None
    history: list[HistoryTurn] | None = None
    question: NonEmpty
    expect_not_found: StrictBool
    expected_answer: StrictStr | None = None
    must_include: list[NonEmpty] = []
    must_not_include: list[NonEmpty] = []
    expected_sources: list[ExpectedSource] | None = None
    notes: StrictStr | None = None

    @model_validator(mode="after")
    def _rules(self) -> "EvalItem":
        if self.id[0] != self.category:
            raise ValueError(f"id: must start with the category letter {self.category}")
        if self.as_user not in SEEDED_USERS:
            raise ValueError(f"as_user: {self.as_user!r} is not a seeded demo user")
        if self.expect_not_found != (self.category in NOT_FOUND_CATEGORIES):
            raise ValueError(
                f"expect_not_found: must be {self.category in NOT_FOUND_CATEGORIES} "
                f"for category {self.category}"
            )
        sources = self.expected_sources or []
        if self.expect_not_found:
            if self.expected_answer is not None:
                raise ValueError("expected_answer: must be absent on a not-found item")
            if sources:
                raise ValueError("expected_sources: must be absent on a not-found item")
        else:
            if not self.expected_answer:
                raise ValueError("expected_answer: required on an answerable item")
            if not sources:
                raise ValueError("expected_sources: at least one source is required")
        has_upload = bool(self.upload)
        if self.upload is not None and not self.upload:
            raise ValueError("upload: must not be empty")
        if (self.section == "upload") != has_upload:
            raise ValueError("upload: set if and only if section is 'upload'")
        if self.category in UPLOAD_CATEGORIES and self.section != "upload":
            raise ValueError(f"section: category {self.category} must use 'upload'")
        if self.category in KB_CATEGORIES and self.section != "kb":
            raise ValueError(f"section: category {self.category} must use 'kb'")
        if self.category == "D":
            if not self.history:
                raise ValueError("history: a follow-up item needs at least one turn")
        elif self.history:
            raise ValueError("history: only category D carries history")
        if self.category == "B":
            locations = {(s.file, p) for s in sources for p in (s.pages or [0])}
            if len(locations) < 2:
                raise ValueError("expected_sources: a multi-chunk item needs 2 or more locations")
        return self


def _label(raw: object, index: int) -> str:
    if isinstance(raw, dict):
        item_id = raw.get("id")
        if isinstance(item_id, str) and item_id:
            return item_id
    return f"#{index}"


def load_items(path: Path) -> list[EvalItem]:
    """Parse and validate every item of ``path``; raise once with all problems."""
    name = path.name
    try:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise QuestionSetError(f"{name}: cannot read the file: {type(exc).__name__}") from None
    if not isinstance(data, list):
        raise QuestionSetError(f"{name}: top level must be a list of items")
    items: list[EvalItem] = []
    problems: list[str] = []
    for index, raw in enumerate(data, start=1):
        label = _label(raw, index)
        if not isinstance(raw, dict):
            problems.append(f"{name}: {label}: item must be a mapping")
            continue
        try:
            items.append(EvalItem.model_validate(raw))
        except ValidationError as exc:
            for err in exc.errors():
                field = ".".join(str(p) for p in err["loc"])
                msg = err["msg"].removeprefix("Value error, ")
                problems.append(f"{name}: {label}: {field + ': ' if field else ''}{msg}")
    if problems:
        raise QuestionSetError("\n".join(problems))
    return items


def _duplicate_ids(items: Sequence[EvalItem]) -> list[str]:
    counts = Counter(i.id for i in items)
    return sorted(item_id for item_id, n in counts.items() if n > 1)


def check_question_set(items: Sequence[EvalItem]) -> None:
    problems = [f"duplicate id {dup}" for dup in _duplicate_ids(items)]
    if len(items) != TOTAL:
        problems.append(f"total: expected {TOTAL}, found {len(items)}")
    answerable = sum(1 for i in items if not i.expect_not_found)
    if answerable != ANSWERABLE:
        problems.append(f"answerable: expected {ANSWERABLE}, found {answerable}")
    not_found = len(items) - answerable
    if not_found != NOT_FOUND:
        problems.append(f"not found: expected {NOT_FOUND}, found {not_found}")
    for category, expected in CATEGORY_COUNTS.items():
        found = sum(1 for i in items if i.category == category)
        if found != expected:
            problems.append(f"category {category}: expected {expected}, found {found}")
    if problems:
        raise QuestionSetError("\n".join(problems))


def check_sources(
    items: Sequence[EvalItem],
    *,
    kb: Mapping[str, Path] | None = None,
    uploads_dir: Path = UPLOADS_DIR,
) -> None:
    kb_map = dict(kb) if kb is not None else kb_sources()
    problems: list[str] = []
    for item in items:
        if item.upload is not None and not (uploads_dir / item.upload).is_file():
            problems.append(f"{item.id}: upload {item.upload!r} is not in {uploads_dir.name}/")
        for src in item.expected_sources or []:
            path: Path | None
            if item.section == "upload":
                if src.file != item.upload:
                    problems.append(f"{item.id}: source {src.file!r} is not the item's upload")
                    continue
                path = uploads_dir / src.file
            else:
                path = kb_map.get(src.file)
                if path is None:
                    problems.append(f"{item.id}: source {src.file!r} is not a KB document")
                    continue
            problems.extend(_page_problems(item.id, src, path))
    if problems:
        raise QuestionSetError("\n".join(problems))


def _page_problems(item_id: str, src: ExpectedSource, path: Path) -> list[str]:
    suffix = Path(src.file).suffix.lower()
    if suffix == ".pdf":
        if not src.pages:
            return [f"{item_id}: pdf source {src.file!r} needs pages"]
        if not path.is_file():
            return [f"{item_id}: file {src.file!r} does not exist"]
        count = len(PdfReader(path).pages)
        return [
            f"{item_id}: {src.file!r} page {p} is beyond its {count} pages"
            for p in src.pages
            if p > count
        ]
    if src.pages:
        return [f"{item_id}: {src.file!r} has no pages; use pages: []"]
    if not path.is_file():
        return [f"{item_id}: file {src.file!r} does not exist"]
    return []


def check_holdout(items: Sequence[EvalItem], main_ids: Collection[str]) -> None:
    if not items:
        return
    problems: list[str] = []
    if len(items) != HOLDOUT_SIZE:
        problems.append(f"holdout: expected 0 or {HOLDOUT_SIZE} items, found {len(items)}")
    answerable = sum(1 for i in items if not i.expect_not_found)
    if answerable != HOLDOUT_ANSWERABLE or len(items) - answerable != HOLDOUT_NOT_FOUND:
        problems.append(
            f"holdout: expected {HOLDOUT_ANSWERABLE} answerable and {HOLDOUT_NOT_FOUND} "
            f"not found, found {answerable} and {len(items) - answerable}"
        )
    problems.extend(f"holdout: duplicate id {dup}" for dup in _duplicate_ids(items))
    for clash in sorted({i.id for i in items} & set(main_ids)):
        problems.append(f"holdout: id {clash} is also in the main set")
    if problems:
        raise QuestionSetError("\n".join(problems))
