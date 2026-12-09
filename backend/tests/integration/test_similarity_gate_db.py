"""Spec 3.2.4 plan tests 17-23 (eval E-17..E-23). Needs the db container (docker compose up -d db).

Real Postgres and a real ``Retriever``; ``InMemoryVectorIndex`` for vectors,
``FakeEmbeddingProvider`` (lexical similarity) for embeddings and ``FakeLLMProvider``. No network.
"""

import math
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.core.usage import UsageEvent
from app.models import Base, Document, Organization, User
from app.models.enums import DocScope, MessageRole, MessageStatus, UsageKind, UserRole
from app.prompts.common import RenderedPrompt
from app.providers.fake_embeddings import fake_vector
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository
from app.repositories.messages import MessageRepository
from app.repositories.vectors import (
    ChunkVector,
    VectorMatch,
    VectorRepository,
    personal_namespace_for,
)
from app.services.retrieval import Retriever
from app.services.similarity_gate import (
    KB_EMPTY_REPLY,
    KB_NOT_FOUND_REPLY,
    GateDecision,
    SimilarityGate,
)
from tests.fakes import FakeEmbeddingProvider, FakeLLMProvider, InMemoryVectorIndex

pytestmark = pytest.mark.integration

DIM = 3072
Sessions = async_sessionmaker[AsyncSession]

Q = "How many casual leave days do employees get?"
G = "How do I claim my gym allowance?"
HR_V2_TEXT = "Employees get 14 days of casual leave per year."
HR_V1_TEXT = "Employees got 12 days of casual leave per year."
TRAVEL_TEXT = "Globex staff fly economy class on every trip."
FLEET_TEXT = "Company cars are serviced every spring."
PROMPT = RenderedPrompt("answer-test", "SYS", "USER")


class ListRecorder:
    def __init__(self) -> None:
        self.events: list[UsageEvent] = []

    async def record(self, event: UsageEvent) -> None:
        self.events.append(event)


@pytest.fixture
async def schema(db_engine: AsyncEngine) -> AsyncIterator[None]:
    async with db_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield
    finally:
        async with db_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)


@pytest.fixture
def sessions(db_engine: AsyncEngine, schema: None) -> Sessions:
    return async_sessionmaker(db_engine, expire_on_commit=False)


def _user(org: Organization, role: UserRole = UserRole.USER) -> User:
    return User(
        id=uuid.uuid4(),
        organization_id=org.id,
        email=f"{uuid.uuid4().hex}@example.test",
        password_hash="not-a-real-hash",  # pragma: allowlist secret
        role=role.value,
    )


def _doc(org: Organization, uploader: User, filename: str, **kw: Any) -> Document:
    kw.setdefault("scope", "kb")
    kw.setdefault("status", "ready")
    kw.setdefault("namespace", org.active_kb_namespace)
    return Document(
        organization_id=org.id,
        uploaded_by=uploader.id,
        filename=filename,
        mime_type="application/pdf",
        size_bytes=10,
        content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        raw_path="raw/key",
        **kw,
    )


def _scope_of(user: User) -> Scope:
    return Scope(organization_id=user.organization_id, user_id=user.id, role=UserRole(user.role))


@dataclass
class Org:
    org: Organization
    admin: User
    user: User

    @property
    def admin_scope(self) -> Scope:
        return _scope_of(self.admin)

    @property
    def scope(self) -> Scope:
        return _scope_of(self.user)


@dataclass
class World:
    orgs: dict[int, Org]
    docs: dict[str, Document]
    index: InMemoryVectorIndex
    embeddings: FakeEmbeddingProvider
    sessions: Sessions

    def vectors(self, session: AsyncSession) -> VectorRepository:
        return VectorRepository(session, self.index, dimension=DIM)

    def make_retriever(self, session: AsyncSession, top_k: int = 5) -> Retriever:
        return Retriever(
            self.embeddings, self.vectors(session), DocumentRepository(session), top_k=top_k
        )

    async def retrieve(
        self, scope: Scope, query: str, rec: ListRecorder | None = None, top_k: int = 5
    ) -> list[VectorMatch]:
        async with self.sessions() as s:
            return await self.make_retriever(s, top_k).retrieve(
                scope, query, usage=rec or ListRecorder()
            )

    async def raw_query(self, scope: Scope, query: str, top_k: int = 5) -> list[VectorMatch]:
        async with self.sessions() as s:
            return await self.vectors(s).query(scope, fake_vector(query, DIM), top_k)

    async def check(
        self,
        scope: Scope,
        matches: list[VectorMatch],
        fake: FakeLLMProvider,
        threshold: float = 0.5,
    ) -> tuple[SimilarityGate, GateDecision]:
        async with self.sessions() as s:
            gate = make_gate(s, fake, threshold)
            return gate, await gate.check(scope, matches)


def make_gate(
    session: AsyncSession, fake: FakeLLMProvider, threshold: float = 0.5
) -> SimilarityGate:
    return SimilarityGate(fake, DocumentRepository(session), threshold=threshold)


async def _add_org(sessions: Sessions, name: str) -> Org:
    org = Organization(name=name)
    async with sessions() as s:
        s.add(org)
        await s.flush()
        admin, user = _user(org, UserRole.ADMIN), _user(org)
        s.add_all([admin, user])
        await s.commit()
    return Org(org, admin, user)


async def _add_doc(sessions: Sessions, doc: Document) -> None:
    async with sessions() as s:
        s.add(doc)
        await s.commit()


@pytest.fixture
async def world(sessions: Sessions) -> World:
    names = {1: "Orbitra", 2: "Globex", 3: "Empty Co", 4: "Stale Co", 5: "Mixed Co"}
    orgs = {n: await _add_org(sessions, name) for n, name in names.items()}
    specs: dict[str, tuple[int, str, str, str]] = {
        "hr_v2": (1, "HR_Leave_Policy_v2.pdf", "ready", HR_V2_TEXT),
        "travel2": (2, "Globex_Travel.pdf", "ready", TRAVEL_TEXT),
        "old": (4, "Old.pdf", "superseded", HR_V1_TEXT),
        "fleet": (5, "Fleet.pdf", "ready", FLEET_TEXT),
        "old5": (5, "Old5.pdf", "superseded", HR_V1_TEXT),
    }
    w = World(
        orgs,
        {},
        InMemoryVectorIndex(dimension=DIM),
        FakeEmbeddingProvider(dimension=DIM),
        sessions,
    )
    for key, (n, filename, status, text) in specs.items():
        doc = _doc(orgs[n].org, orgs[n].admin, filename, status=status)
        await _add_doc(sessions, doc)
        async with sessions() as s:
            await w.vectors(s).upsert(
                orgs[n].admin_scope,
                doc.id,
                [ChunkVector(0, fake_vector(text, DIM), text, page=2)],
                chunker_version="sa-1",
                embedding_model="fake-embedding",
            )
        w.docs[key] = doc
    return w


async def _consume(gate: SimilarityGate, decision: GateDecision, rec: ListRecorder) -> None:
    async for _ in gate.open_stream(decision, PROMPT, usage=rec):
        pass


# 17
async def test_below_threshold_turn_is_not_found_and_stored_with_top_score_AC_3_2_04(
    world: World,
) -> None:
    w, fake, rec = world, FakeLLMProvider(), ListRecorder()
    scope = w.orgs[1].scope
    matches = await w.retrieve(scope, G, rec)
    assert matches and matches[0].score < 0.5  # precondition

    _, decision = await w.check(scope, matches, fake)

    assert decision.outcome == "below_threshold"
    assert decision.top_score == matches[0].score
    assert decision.matches == ()
    assert fake.calls == []
    assert [e.kind for e in rec.events] == [UsageKind.EMBED_QUERY]
    assert decision.status is not None and decision.reply is not None

    async with w.sessions() as s:
        chat = await ChatRepository(s).create_kb(scope)
        await MessageRepository(s).insert(
            scope,
            chat.id,
            role=MessageRole.ASSISTANT,
            content=decision.reply,
            status=decision.status,
            top_score=decision.top_score,
        )
        await s.commit()
    async with w.sessions() as s:
        [message] = await MessageRepository(s).list_for_chat(scope, chat.id)
    assert message.status == "not_found"
    assert message.citations == []
    assert message.content == KB_NOT_FOUND_REPLY
    assert message.top_score == pytest.approx(decision.top_score, abs=1e-6)


# 18
async def test_answerable_turn_opens_gate_and_calls_llm_once_AC_3_2_04(world: World) -> None:
    w, fake, rec = world, FakeLLMProvider(), ListRecorder()
    scope = w.orgs[1].scope
    matches = await w.retrieve(scope, Q, rec)
    assert matches and matches[0].score >= 0.5  # precondition

    gate, decision = await w.check(scope, matches, fake)
    assert fake.calls == []  # check alone never calls the model (eval addition)
    await _consume(gate, decision, rec)

    assert decision.outcome == "open"
    assert w.docs["hr_v2"].id in {m.doc_id for m in decision.matches}
    assert len(fake.calls) == 1
    assert (fake.calls[0].method, fake.calls[0].kind) == ("stream", UsageKind.ANSWER)
    assert [e.kind for e in rec.events] == [UsageKind.EMBED_QUERY, UsageKind.ANSWER]


# 19
async def test_threshold_equal_to_real_top_score_passes(world: World) -> None:
    w, scope = world, world.orgs[1].scope
    matches = await w.retrieve(scope, Q)
    score = matches[0].score

    fake = FakeLLMProvider()
    gate, decision = await w.check(scope, matches, fake, threshold=score)
    assert decision.outcome == "open"
    await _consume(gate, decision, ListRecorder())
    assert len(fake.calls) == 1

    fresh = FakeLLMProvider()
    _, above = await w.check(scope, matches, fresh, threshold=math.nextafter(score, math.inf))
    assert above.outcome == "below_threshold"
    assert fresh.calls == []


# 20
async def test_empty_kb_and_superseded_only_kb_get_the_empty_kb_reply(world: World) -> None:
    w = world
    stale = await w.raw_query(w.orgs[4].scope, Q)
    assert w.docs["old"].id in {m.doc_id for m in stale}  # the leftover is really in the index
    async with w.sessions() as s:  # another organization does have a ready document
        assert await DocumentRepository(s).has_ready(w.orgs[1].scope, doc_scope=DocScope.KB)

    for n in (3, 4):
        fake = FakeLLMProvider()
        scope = w.orgs[n].scope
        matches = await w.retrieve(scope, Q)
        assert matches == []

        _, decision = await w.check(scope, matches, fake)

        assert decision.outcome == "kb_empty"
        assert decision.reply == KB_EMPTY_REPLY
        assert decision.status == MessageStatus.NOT_FOUND
        assert decision.top_score is None
        assert fake.calls == []


# 21
async def test_superseded_only_matches_with_a_ready_kb_are_not_found(world: World) -> None:
    w, fake = world, FakeLLMProvider()
    scope = w.orgs[5].scope
    raw = await w.raw_query(scope, Q, top_k=1)
    assert [m.doc_id for m in raw] == [w.docs["old5"].id]  # precondition

    matches = await w.retrieve(scope, Q, top_k=1)
    assert matches == []
    _, decision = await w.check(scope, matches, fake)

    assert decision.outcome == "no_matches"
    assert decision.reply == KB_NOT_FOUND_REPLY
    assert fake.calls == []


# 22
@pytest.mark.parametrize("status", ["pending", "processing", "failed", "deleting", "superseded"])
async def test_has_ready_repository_contract(world: World, status: str) -> None:
    w = world
    kb, personal = DocScope.KB, DocScope.PERSONAL

    only = await _add_org(w.sessions, "One Status Co")
    doc = _doc(only.org, only.admin, "One.pdf", status=status)
    await _add_doc(w.sessions, doc)

    mine = await _add_org(w.sessions, "Personal Co")
    await _add_doc(
        w.sessions,
        _doc(
            mine.org,
            mine.user,
            "Mine.pdf",
            scope="personal",
            owner_user_id=mine.user.id,
            namespace=personal_namespace_for(mine.org.id, mine.user.id),
        ),
    )

    async with w.sessions() as s:
        repo = DocumentRepository(s)
        assert await repo.has_ready(w.orgs[1].scope, doc_scope=kb) is True
        assert await repo.has_ready(w.orgs[3].scope, doc_scope=kb) is False
        assert await repo.has_ready(only.scope, doc_scope=kb) is False

        assert await repo.has_ready(mine.scope, doc_scope=kb) is False
        assert await repo.has_ready(mine.scope, doc_scope=personal) is True
        assert await repo.has_ready(mine.admin_scope, doc_scope=personal) is False

        with pytest.raises(TypeError):
            await repo.has_ready(object(), doc_scope=kb)  # type: ignore[arg-type]

    async with w.sessions() as s:
        await s.execute(
            update(Document).where(Document.id == doc.id).values(status="ready", superseded_by=None)
        )
        await s.commit()
    async with w.sessions() as s:
        repo = DocumentRepository(s)
        assert await repo.has_ready(only.scope, doc_scope=kb) is True  # positive control


# 23
async def test_org2_user_asking_org1_kb_question_is_not_found_ISO_04_AC_3_2_04(
    world: World,
) -> None:
    w, fake = world, FakeLLMProvider()
    scope = w.orgs[2].scope
    matches = await w.retrieve(scope, Q)
    assert w.docs["hr_v2"].id not in {m.doc_id for m in matches}

    _, decision = await w.check(scope, matches, fake)

    assert decision.outcome == "below_threshold"
    assert decision.reply == KB_NOT_FOUND_REPLY
    assert fake.calls == []

    # positive control
    own = w.orgs[1].scope
    _, opened = await w.check(own, await w.retrieve(own, Q), FakeLLMProvider())
    assert opened.outcome == "open"
