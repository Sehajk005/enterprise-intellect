"""Unit tests for UsageEvent (spec 2.1.2, test 27; D6 kinds follow the Backend Schema)."""

import pytest

from app.core.usage import UsageEvent
from app.models.enums import UsageKind


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("embed_doc", UsageKind.EMBED_DOC), ("embed_query", UsageKind.EMBED_QUERY)],
)
def test_usage_event_kinds_follow_backend_schema_D6(raw: str, expected: UsageKind) -> None:
    event = UsageEvent(kind=raw, model="gemini-embedding-2")  # type: ignore[arg-type]

    assert event.kind is expected


def test_usage_event_rejects_legacy_embed_kind() -> None:
    with pytest.raises(ValueError):
        UsageEvent(kind="embed", model="m")  # type: ignore[arg-type]


@pytest.mark.parametrize("field", ["input_tokens", "output_tokens", "latency_ms"])
def test_usage_event_rejects_negative_numbers(field: str) -> None:
    with pytest.raises(ValueError):
        UsageEvent(UsageKind.EMBED_DOC, "m", **{field: -1})
