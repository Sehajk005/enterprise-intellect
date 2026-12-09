"""rewrite-v1 template (spec 3.2.2, plan tests 15-16)."""

import pytest

from app.models.enums import MessageRole
from app.prompts import rewrite_v1
from app.prompts.common import HistoryTurn, RenderedPrompt

TURNS = [
    HistoryTurn(MessageRole.USER, "How many casual leave days do employees get?"),
    HistoryTurn(MessageRole.ASSISTANT, "Employees get 14 days of casual leave per year."),
]
SNAPSHOT_USER = (
    "Conversation:\n"
    "User: How many casual leave days do employees get?\n"
    "Assistant: Employees get 14 days of casual leave per year.\n"
    "\n"
    "Last question: And for contractors?"
)


def test_rewrite_v1_template_snapshot() -> None:
    assert rewrite_v1.VERSION == "rewrite-v1"
    assert rewrite_v1.SYSTEM == (
        "Rewrite the last question as a standalone search query using this conversation; "
        "output only the query."
    )
    assert rewrite_v1.render("And for contractors?", TURNS) == RenderedPrompt(
        "rewrite-v1", rewrite_v1.SYSTEM, SNAPSHOT_USER
    )
    with pytest.raises(ValueError):
        rewrite_v1.render("q", [])


def test_render_keeps_braces_and_multiline_content() -> None:
    turn = HistoryTurn(MessageRole.USER, "line 1\nline 2 {history} {0}")
    prompt = rewrite_v1.render("q?", [turn])
    assert "User: line 1\nline 2 {history} {0}" in prompt.user
    assert prompt.user.count("Last question: ") == 1
