"""QueryRewriter on the frozen D01-D04 follow-up items (spec 3.2.2, plan test 20, eval E-20).

Reads backend/eval/questions.yaml read-only through scripts.eval_questions.
"""

import functools
from typing import Final

import pytest

from app.core.usage import UsageEvent
from app.models.enums import MessageRole, UsageKind
from app.prompts import rewrite_v1
from app.prompts.common import HistoryTurn
from app.services.query_rewrite import QueryRewriter
from scripts.eval_questions import QUESTIONS_PATH, EvalItem, load_items
from tests.fakes import FakeLLMProvider

D_IDS: Final = ("D01", "D02", "D03", "D04")


class ListRecorder:
    def __init__(self) -> None:
        self.events: list[UsageEvent] = []

    async def record(self, event: UsageEvent) -> None:
        self.events.append(event)


@functools.cache
def _d_items() -> dict[str, EvalItem]:
    return {i.id: i for i in load_items(QUESTIONS_PATH) if i.category == "D"}


@pytest.mark.parametrize("item_id", D_IDS)
async def test_rewrite_input_for_eval_follow_up_items_AC_3_2_02_E_20(item_id: str) -> None:
    items = _d_items()
    assert sorted(items) == list(D_IDS)
    item = items[item_id]
    assert item.category == "D"
    assert item.history
    history = item.history
    turns = [HistoryTurn(MessageRole.USER, h.user) for h in history]
    fake, rec = FakeLLMProvider(), ListRecorder()
    fake.script(f"rewritten {item_id}")

    result = await QueryRewriter(fake, history_messages=6).rewrite(item.question, turns, usage=rec)

    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call.method == "generate"
    assert call.kind == UsageKind.REWRITE
    assert call.temperature == 0.0
    assert call.system == rewrite_v1.SYSTEM
    expected = (
        "Conversation:\n"
        + "\n".join(f"User: {h.user}" for h in history)
        + "\n\nLast question: "
        + item.question
    )
    assert call.user == expected
    lines = call.user.splitlines()
    for h in history:
        assert call.user.count(h.user) == 1
        assert f"User: {h.user}" in lines
    assert call.user.count(item.question) == 1
    assert call.user.endswith("Last question: " + item.question)
    assert result.query == result.rewritten_query == f"rewritten {item_id}"
    assert result.outcome == "rewritten"
    assert [e.kind for e in rec.events] == [UsageKind.REWRITE]
