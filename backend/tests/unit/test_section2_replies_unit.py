"""Spec 4.2.2 plan tests U1-U7 (eval EV-01..EV-07): the Section 2 fixed reply on the gate decision.
No network, no DB."""

import uuid
from typing import cast

import pytest

from app.core.scope import Scope
from app.core.usage import UsageEvent
from app.models.enums import DocScope, MessageStatus, UserRole
from app.prompts import answer_v1
from app.prompts.common import RenderedPrompt
from app.repositories.documents import DocumentRepository
from app.repositories.vectors import VectorMatch
from app.services.citations import cite_answer
from app.services.similarity_gate import (
    KB_EMPTY_REPLY,
    KB_NOT_FOUND_REPLY,
    UPLOAD_NOT_FOUND_REPLY,
    GateClosedError,
    GateDecision,
    SimilarityGate,
)
from tests.fakes import FakeLLMProvider

DOC_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
PROMPT = RenderedPrompt("answer-test", "SYS", "USER")
S01 = "What is the deadline in this brief?"
DEADLINE = "DEADLINE: final report due 30 September 2026"


class ListRecorder:
    def __init__(self) -> None:
        self.events: list[UsageEvent] = []

    async def record(self, event: UsageEvent) -> None:
        self.events.append(event)


class StubDocuments:
    def __init__(self, result: bool = True, forbidden: bool = False) -> None:
        self.result = result
        self.forbidden = forbidden
        self.calls: list[tuple[Scope, DocScope]] = []

    async def has_ready(self, scope: Scope, *, doc_scope: DocScope) -> bool:
        self.calls.append((scope, doc_scope))
        if self.forbidden:
            raise AssertionError("has_ready must not be called for a document chat")
        return self.result


def _match(
    score: float, *, idx: int = 0, page: int | None = 2, text: str = DEADLINE
) -> VectorMatch:
    return VectorMatch(
        doc_id=DOC_ID,
        chunk_index=idx,
        score=score,
        doc_version=1,
        filename="Project_Brief_Alpha.pdf",
        page=page,
        section=None,
        chunker_version="sa-1",
        embedding_model="m",
        text=text,
    )


def _matches(*scores: float) -> list[VectorMatch]:
    return [_match(score, idx=i) for i, score in enumerate(scores)]


def _scope() -> Scope:
    return Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)


def _gate(fake: FakeLLMProvider, docs: StubDocuments, threshold: float = 0.5) -> SimilarityGate:
    return SimilarityGate(fake, cast(DocumentRepository, docs), threshold=threshold)


# U1 (EV-01)
def test_fr_4_2_03_upload_not_found_text_matches_spec() -> None:
    assert UPLOAD_NOT_FOUND_REPLY == "I couldn't find this in the uploaded document."
    assert UPLOAD_NOT_FOUND_REPLY != KB_NOT_FOUND_REPLY
    assert KB_NOT_FOUND_REPLY == "I couldn't find this in the company documents."


# U2 (EV-02)
async def test_ac_4_2_02_fr_4_2_03_document_chat_below_threshold_reply_is_upload_text() -> None:
    fake, docs, rec = (
        FakeLLMProvider(temperature=0.15),
        StubDocuments(forbidden=True),
        ListRecorder(),
    )
    gate = _gate(fake, docs)

    decision = await gate.check(_scope(), _matches(0.49, 0.3), doc_id=DOC_ID)
    with pytest.raises(GateClosedError):
        gate.open_stream(decision, PROMPT, usage=rec)

    assert decision.outcome == "below_threshold"
    assert decision.reply == UPLOAD_NOT_FOUND_REPLY
    assert decision.not_found_text == UPLOAD_NOT_FOUND_REPLY
    assert decision.status == MessageStatus.NOT_FOUND
    assert decision.matches == ()
    assert decision.top_score == 0.49
    assert fake.calls == []
    assert docs.calls == []


# U3 (EV-03)
async def test_fr_4_2_03_document_chat_no_matches_reply_is_upload_text() -> None:
    fake, docs = FakeLLMProvider(temperature=0.15), StubDocuments(forbidden=True)
    decision = await _gate(fake, docs).check(_scope(), [], doc_id=DOC_ID)

    assert decision.outcome == "no_matches"
    assert decision.reply == UPLOAD_NOT_FOUND_REPLY
    assert decision.top_score is None
    assert fake.calls == []
    assert docs.calls == []


# U4 (EV-04)
async def test_fr_4_2_03_open_document_decision_carries_upload_text() -> None:
    fake, docs = FakeLLMProvider(temperature=0.15), StubDocuments()
    inputs = _matches(0.9, 0.6)
    decision = await _gate(fake, docs).check(_scope(), inputs, doc_id=DOC_ID)

    assert decision.outcome == "open"
    assert decision.reply is None
    assert decision.status is None
    assert decision.not_found_text == UPLOAD_NOT_FOUND_REPLY
    assert list(decision.matches) == inputs


# U5 (EV-05)
@pytest.mark.parametrize("scores", [[], [0.3], [0.5], [0.9, 0.2]])
async def test_d11_fr_4_2_03_gate_differs_only_in_not_found_text(scores: list[float]) -> None:
    fake = FakeLLMProvider(temperature=0.15)
    gate = _gate(fake, StubDocuments(result=True))
    inputs = _matches(*scores)

    kb = await gate.check(_scope(), inputs)
    upload = await gate.check(_scope(), inputs, doc_id=DOC_ID)

    assert kb.outcome == upload.outcome
    assert kb.top_score == upload.top_score
    assert kb.matches == upload.matches
    assert kb.status == upload.status
    assert kb.is_open == upload.is_open
    assert kb.not_found_text == KB_NOT_FOUND_REPLY
    assert upload.not_found_text == UPLOAD_NOT_FOUND_REPLY


# U6 (EV-06)
async def test_kb_decisions_keep_section_1_texts() -> None:
    fake = FakeLLMProvider(temperature=0.15)
    ready = _gate(fake, StubDocuments(result=True))
    below = await ready.check(_scope(), _matches(0.2))
    none = await ready.check(_scope(), [])
    opened = await ready.check(_scope(), _matches(0.9))
    empty = await _gate(fake, StubDocuments(result=False)).check(_scope(), [])

    assert below.outcome == "below_threshold"
    assert below.reply == below.not_found_text == KB_NOT_FOUND_REPLY
    assert none.outcome == "no_matches"
    assert none.reply == none.not_found_text == KB_NOT_FOUND_REPLY
    assert empty.outcome == "kb_empty"
    assert empty.reply == KB_EMPTY_REPLY
    assert opened.not_found_text == KB_NOT_FOUND_REPLY

    hand_built = GateDecision("below_threshold", 0.1, ())
    assert hand_built.not_found_text == KB_NOT_FOUND_REPLY
    assert hand_built.reply == KB_NOT_FOUND_REPLY


# U7 (EV-07, strengthened)
def test_fr_4_2_03_same_prompt_and_citation_rules_for_upload_text() -> None:
    chunk = _match(0.9, text=DEADLINE)
    prompt = answer_v1.render(
        org_name="Orbitra",
        question=S01,
        chunks=[chunk],
        history=[],
        max_history=6,
        not_found_text=UPLOAD_NOT_FOUND_REPLY,
    )
    assert prompt.version == "answer-v1"
    assert prompt.system == answer_v1.SYSTEM_TEMPLATE.format(
        org_name="Orbitra", not_found_text=UPLOAD_NOT_FOUND_REPLY
    )
    assert "company documents" not in prompt.system

    chunks = [_match(0.9, idx=0), _match(0.8, idx=1)]
    for reply in (
        UPLOAD_NOT_FOUND_REPLY,
        f"**{UPLOAD_NOT_FOUND_REPLY}**",
        "I couldn’t find this in the uploaded document.",
        "I couldn't find this in the uploaded document",
        UPLOAD_NOT_FOUND_REPLY.upper(),
    ):
        cited = cite_answer(reply, chunks, not_found_text=UPLOAD_NOT_FOUND_REPLY)
        assert cited.status is MessageStatus.NOT_FOUND
        assert cited.citations == ()

    answered = cite_answer(
        "The final report is due 30 September 2026.",
        chunks,
        not_found_text=UPLOAD_NOT_FOUND_REPLY,
    )
    assert answered.status is MessageStatus.COMPLETE
    assert len(answered.citations) == 1

    mixed = cite_answer(
        UPLOAD_NOT_FOUND_REPLY + " However, the final report is due 30 September 2026.",
        chunks,
        not_found_text=UPLOAD_NOT_FOUND_REPLY,
    )
    assert mixed.status is MessageStatus.COMPLETE
    assert len(mixed.citations) == 1
