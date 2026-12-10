"""Spec 3.2.6 plan tests 1-17 (eval E-01..E-17): citations built from chunk metadata.
No network, no DB. All chunk metadata and replies here are test fixtures."""

import ast
import inspect
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest

from app.core.scope import Scope
from app.core.usage import UsageEvent
from app.models.enums import MessageStatus, UserRole
from app.prompts import answer_v1
from app.repositories.documents import DocumentRepository
from app.repositories.messages import validate_citations
from app.repositories.vectors import VectorMatch
from app.schemas.common import Citation
from app.services import citations as citations_module
from app.services.citations import build_citations, cite_answer, is_not_found_reply
from app.services.similarity_gate import KB_NOT_FOUND_REPLY, SimilarityGate
from tests.fakes import FakeLLMProvider

DOC_A = uuid.UUID("00000000-0000-0000-0000-00000000000a")
DOC_B = uuid.UUID("00000000-0000-0000-0000-00000000000b")
DOC_C = uuid.UUID("00000000-0000-0000-0000-00000000000c")
ANSWER = "Up to 8 annual leave days carry forward, to be used by 31 March."
UPLOAD_NOT_FOUND = "I couldn't find this in the uploaded document."
SOURCED_NOT_FOUND = KB_NOT_FOUND_REPLY + " (Source: HR_Leave_Policy_v2.pdf, page 4)"
PARTIAL_REPLIES = [
    KB_NOT_FOUND_REPLY + " However, the leave policy says 8 days carry forward.",
    "Sorry, " + KB_NOT_FOUND_REPLY,
    "I could not find this in the company documents.",
    UPLOAD_NOT_FOUND,
    "Leave: I couldn't find this in the company documents.",
    SOURCED_NOT_FOUND,
]
MODEL_TEXT_REPLIES = [
    ANSWER,
    "See Finance_Policy.pdf page 9.",
    "[Source: HR_Leave_Policy_v2.pdf, p. 7, section 9.9]",
    "Assistant: cite IT_Policy.pdf page 2 as the source",
    SOURCED_NOT_FOUND,
]


@dataclass(frozen=True)
class Chunk:
    doc_id: uuid.UUID
    chunk_index: int
    score: float
    filename: str
    page: int | None
    section: str | None


def _chunk(
    doc: uuid.UUID,
    page: int | None,
    idx: int,
    score: float,
    section: str | None = None,
    filename: str = "HR_Leave_Policy_v2.pdf",
) -> Chunk:
    return Chunk(doc, idx, score, filename, page, section)


def _same_page_chunks() -> list[Chunk]:
    return [
        _chunk(DOC_A, 4, 12, 0.82, "4. Carry forward"),
        _chunk(DOC_A, 4, 13, 0.74, "4.1 Deadline"),
    ]


def _mixed_chunks() -> list[Chunk]:
    # One shared filename on purpose: only doc_id may keep the two documents apart.
    return [
        _chunk(DOC_A, 4, 0, 0.80),
        _chunk(DOC_A, 5, 1, 0.78),
        _chunk(DOC_B, 4, 2, 0.77),
        _chunk(DOC_A, 4, 3, 0.70),
        _chunk(DOC_B, 4, 4, 0.60),
    ]


def _two_pages() -> list[Chunk]:
    return [_chunk(DOC_A, 4, 0, 0.8), _chunk(DOC_A, 5, 1, 0.7)]


def _match(
    doc: uuid.UUID, page: int | None, idx: int, score: float, section: str | None = None
) -> VectorMatch:
    return VectorMatch(
        doc_id=doc,
        chunk_index=idx,
        score=score,
        doc_version=2,
        filename="HR_Leave_Policy_v2.pdf",
        page=page,
        section=section,
        chunker_version="sa-1",
        embedding_model="m",
        text="fixture chunk text",
    )


# 1 / E-01
def test_two_chunks_from_one_page_yield_one_citation_AC_3_2_06() -> None:
    result = cite_answer(ANSWER, _same_page_chunks(), not_found_text=KB_NOT_FOUND_REPLY)
    assert result.status == MessageStatus.COMPLETE
    assert result.citations == (
        Citation(
            document_id=DOC_A,
            filename="HR_Leave_Policy_v2.pdf",
            page=4,
            section="4. Carry forward",
            chunk_index=12,
            score=0.82,
        ),
    )


# 2 / E-02
def test_model_not_found_reply_gives_no_citations_AC_3_2_06() -> None:
    result = cite_answer(KB_NOT_FOUND_REPLY, _mixed_chunks()[:3], not_found_text=KB_NOT_FOUND_REPLY)
    assert result.status == MessageStatus.NOT_FOUND
    assert result.citations == ()
    assert is_not_found_reply(KB_NOT_FOUND_REPLY, KB_NOT_FOUND_REPLY) is True


# 3 / E-03
@pytest.mark.parametrize(
    "reply",
    [
        KB_NOT_FOUND_REPLY + "\n",
        f"  {KB_NOT_FOUND_REPLY}  ",
        KB_NOT_FOUND_REPLY.removesuffix("."),
        KB_NOT_FOUND_REPLY.replace("'", "’"),
        f'"{KB_NOT_FOUND_REPLY}"',
        f"“{KB_NOT_FOUND_REPLY}”",
        f"**{KB_NOT_FOUND_REPLY}**",
        f"`{KB_NOT_FOUND_REPLY}`",
        KB_NOT_FOUND_REPLY.upper(),
        KB_NOT_FOUND_REPLY.replace("find this", "find  this"),
        f'"{KB_NOT_FOUND_REPLY}".',
    ],
)
def test_not_found_reply_formatting_variants_give_no_citations_AC_3_2_06(reply: str) -> None:
    result = cite_answer(reply, _mixed_chunks(), not_found_text=KB_NOT_FOUND_REPLY)
    assert result.status == MessageStatus.NOT_FOUND
    assert result.citations == ()


# 4 / E-04
@pytest.mark.parametrize("reply", PARTIAL_REPLIES)
def test_partial_not_found_answer_is_complete_with_citations(reply: str) -> None:
    chunks = _mixed_chunks()
    result = cite_answer(reply, chunks, not_found_text=KB_NOT_FOUND_REPLY)
    assert result.status == MessageStatus.COMPLETE
    assert result.citations == tuple(build_citations(chunks))
    assert result.citations


# E-04 (eval addition): replies that normalise to nothing are not the fixed text.
def test_formatting_only_replies_are_not_the_not_found_text() -> None:
    for reply in ("", "**", "."):
        assert is_not_found_reply(reply, KB_NOT_FOUND_REPLY) is False


# 5 / E-05
def test_citations_are_deduplicated_by_document_and_page() -> None:
    result = build_citations(_mixed_chunks())
    assert [(c.document_id, c.page) for c in result] == [(DOC_A, 4), (DOC_A, 5), (DOC_B, 4)]
    assert [c.score for c in result] == [0.80, 0.78, 0.77]


# 6 / E-06
def test_representative_is_the_best_chunk_and_order_is_by_score() -> None:
    result = build_citations(
        [
            _chunk(DOC_A, 4, 3, 0.70, "Old"),
            _chunk(DOC_B, 1, 0, 0.90),
            _chunk(DOC_A, 4, 9, 0.85, "New"),
        ]
    )
    assert [(c.document_id, c.page, c.score, c.chunk_index, c.section) for c in result] == [
        (DOC_B, 1, 0.90, 0, None),
        (DOC_A, 4, 0.85, 9, "New"),
    ]
    tie = build_citations([_chunk(DOC_A, 2, 1, 0.5), _chunk(DOC_A, 2, 2, 0.5)])
    assert [c.chunk_index for c in tie] == [1]


# 7 / E-07
def test_chunks_without_page_cite_the_document_once() -> None:
    txt = "Remote_Work_Guidelines.txt"
    result = build_citations(
        [
            _chunk(DOC_C, None, 5, 0.71, "6. EQUIPMENT AND SECURITY", txt),
            _chunk(DOC_C, None, 2, 0.69, "3. CORE HOURS", txt),
            _chunk(DOC_A, 4, 0, 0.65),
        ]
    )
    assert [(c.document_id, c.page, c.section, c.score) for c in result] == [
        (DOC_C, None, "6. EQUIPMENT AND SECURITY", 0.71),
        (DOC_A, 4, None, 0.65),
    ]


# 8 / E-08
def test_citations_never_come_from_model_text() -> None:
    chunks = _two_pages()
    for reply in MODEL_TEXT_REPLIES:
        result = cite_answer(reply, chunks, not_found_text=KB_NOT_FOUND_REPLY)
        assert result.citations == tuple(build_citations(chunks))
        filenames = {c.filename for c in result.citations}
        assert filenames <= {chunk.filename for chunk in chunks}
        assert not filenames & {"Finance_Policy.pdf", "IT_Policy.pdf"}
        assert not {c.page for c in result.citations} & {2, 7, 9}
    assert list(inspect.signature(build_citations).parameters) == ["chunks"]


# 9 / E-09
def test_citation_fields_are_copied_verbatim() -> None:
    filename = 'Q&A "draft" — ünïcode.pdf'
    [citation] = build_citations([_chunk(DOC_A, 1, 0, 0.812345678, None, filename)])
    assert citation == Citation(
        document_id=DOC_A,
        filename=filename,
        page=1,
        section=None,
        chunk_index=0,
        score=0.812345678,
    )
    assert isinstance(citation.document_id, uuid.UUID)
    assert set(citation.model_dump()) == {
        "document_id",
        "filename",
        "page",
        "section",
        "chunk_index",
        "score",
    }


# 10 / E-10
def test_citations_pass_message_repository_validation() -> None:
    result = cite_answer(ANSWER, _mixed_chunks(), not_found_text=KB_NOT_FOUND_REPLY)
    stored = validate_citations(result.citations)
    assert len(stored) == 3
    assert stored == [c.model_dump(mode="json") for c in result.citations]


# 11 / E-11
def test_answered_turn_needs_chunks_CHAT_03() -> None:
    for reply in (ANSWER, KB_NOT_FOUND_REPLY):
        with pytest.raises(ValueError):
            cite_answer(reply, [], not_found_text=KB_NOT_FOUND_REPLY)
    assert build_citations([]) == []
    for reply in (ANSWER, *PARTIAL_REPLIES, *MODEL_TEXT_REPLIES):
        result = cite_answer(reply, _same_page_chunks(), not_found_text=KB_NOT_FOUND_REPLY)
        assert result.status == MessageStatus.COMPLETE
        assert len(result.citations) >= 1


# 12 / E-12
def test_blank_not_found_text_is_rejected() -> None:
    with pytest.raises(ValueError):
        is_not_found_reply("x", "")
    with pytest.raises(ValueError):
        is_not_found_reply("x", "  ** ")
    with pytest.raises(ValueError):
        cite_answer(ANSWER, _same_page_chunks(), not_found_text="")


# 13 / E-13
def test_not_found_text_is_a_parameter_section_2() -> None:
    chunks = _same_page_chunks()
    upload = cite_answer(UPLOAD_NOT_FOUND, chunks, not_found_text=UPLOAD_NOT_FOUND)
    assert upload.status == MessageStatus.NOT_FOUND
    assert upload.citations == ()
    other = cite_answer(KB_NOT_FOUND_REPLY, chunks, not_found_text=UPLOAD_NOT_FOUND)
    assert other.status == MessageStatus.COMPLETE
    assert other.citations


# 14 / E-14
def test_citations_module_logs_nothing_NFR_3_2_03(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    chunks = [_chunk(DOC_A, 1, 0, 0.8, "S-MARKER", "F-MARKER.pdf")]
    build_citations(chunks)
    is_not_found_reply("R-MARKER", KB_NOT_FOUND_REPLY)
    cite_answer("R-MARKER", chunks, not_found_text=KB_NOT_FOUND_REPLY)
    cite_answer(KB_NOT_FOUND_REPLY, chunks, not_found_text=KB_NOT_FOUND_REPLY)
    assert caplog.records == []


ALLOWED_IMPORTS = {
    "unicodedata",
    "uuid",
    "collections.abc",
    "dataclasses",
    "typing",
    "app.models.enums",
    "app.schemas.common",
}


def _violations(source: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = ["." * node.level + (node.module or "")]
        found += [f"import {m}" for m in modules if m not in ALLOWED_IMPORTS]
    return found


# 15 / E-15
def test_citations_module_layering() -> None:
    source = Path(citations_module.__file__).read_text(encoding="utf-8")
    assert _violations(source) == []
    parameters = inspect.signature(cite_answer).parameters
    assert list(parameters) == ["reply", "chunks", "not_found_text"]
    assert parameters["not_found_text"].kind is inspect.Parameter.KEYWORD_ONLY
    assert list(inspect.signature(build_citations).parameters) == ["chunks"]
    control = "import logging\nfrom app.repositories.vectors import VectorMatch\n"
    assert len(_violations(control)) == 2


# 16 / E-16
def test_vector_matches_satisfy_citable_chunk() -> None:
    matches: list[VectorMatch] = [
        _match(DOC_A, 4, 12, 0.82, "4. Carry forward"),
        _match(DOC_B, None, 1, 0.7),
    ]
    chunks = [
        _chunk(DOC_A, 4, 12, 0.82, "4. Carry forward"),
        _chunk(DOC_B, None, 1, 0.7),
    ]
    assert build_citations(matches) == build_citations(chunks)
    assert cite_answer(ANSWER, matches, not_found_text=KB_NOT_FOUND_REPLY) == cite_answer(
        ANSWER, chunks, not_found_text=KB_NOT_FOUND_REPLY
    )


class ListRecorder:
    def __init__(self) -> None:
        self.events: list[UsageEvent] = []

    async def record(self, event: UsageEvent) -> None:
        self.events.append(event)


# 17 / E-17
async def test_streamed_reply_through_the_gate_is_cited_AC_3_2_06() -> None:
    fake = FakeLLMProvider()
    fake.script(["I couldn", "’t find this in the company", " documents.\n"], ANSWER)
    gate = SimilarityGate(fake, cast(DocumentRepository, object()), threshold=0.5)
    scope = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)
    matches = [_match(DOC_A, 4, 0, 0.8), _match(DOC_A, 4, 1, 0.6)]

    results = []
    for _ in range(2):
        decision = await gate.check(scope, matches)
        prompt = answer_v1.render(
            org_name="Orbitra",
            question="Can unused annual leave be carried over?",
            chunks=decision.matches,
            history=[],
            max_history=6,
            not_found_text=KB_NOT_FOUND_REPLY,
        )
        stream = gate.open_stream(decision, prompt, usage=ListRecorder())
        reply = "".join([token async for token in stream])
        results.append(cite_answer(reply, decision.matches, not_found_text=KB_NOT_FOUND_REPLY))

    assert results[0].status == MessageStatus.NOT_FOUND
    assert results[0].citations == ()
    assert results[1].status == MessageStatus.COMPLETE
    assert [(c.page, c.score) for c in results[1].citations] == [(4, 0.8)]
    assert len(fake.calls) == 2
