"""failure_message: the fixed, friendly text stored when a job fails (spec 2.4.3, tests 1-4, EV-05)."""

import pytest

from app.core.errors import (
    EMPTY_DOCUMENT_MESSAGE,
    NO_TEXT_LAYER_MESSAGE,
    UNREADABLE_DOCUMENT_MESSAGE,
    NoTextLayerError,
    NotFoundError,
    UnreadableDocumentError,
    UpstreamUnavailableError,
)
from app.providers.storage import StorageError
from app.repositories.base import ScopeMismatchError
from app.services.ingestion_job import (
    JOB_FAILED_MESSAGE,
    JOB_UPSTREAM_FAILED_MESSAGE,
    failure_message,
)

ALL_MESSAGES = {
    NO_TEXT_LAYER_MESSAGE,
    UNREADABLE_DOCUMENT_MESSAGE,
    EMPTY_DOCUMENT_MESSAGE,
    JOB_UPSTREAM_FAILED_MESSAGE,
    JOB_FAILED_MESSAGE,
}


def test_ac_2_4_03_failure_message_for_scanned_pdf_is_scanned_message() -> None:
    expected = "This PDF has no readable text. Scanned PDFs aren't supported yet."
    assert failure_message(NoTextLayerError()) == NO_TEXT_LAYER_MESSAGE == expected
    assert failure_message(NoTextLayerError("other text")) == NO_TEXT_LAYER_MESSAGE


def test_failure_message_unreadable_uses_only_known_messages() -> None:
    assert failure_message(UnreadableDocumentError()) == UNREADABLE_DOCUMENT_MESSAGE
    assert (
        failure_message(UnreadableDocumentError(EMPTY_DOCUMENT_MESSAGE)) == EMPTY_DOCUMENT_MESSAGE
    )
    assert (
        failure_message(UnreadableDocumentError("Zebra quartz secret"))
        == UNREADABLE_DOCUMENT_MESSAGE
    )


def test_failure_message_upstream_after_retries() -> None:
    message = failure_message(UpstreamUnavailableError())
    assert message == JOB_UPSTREAM_FAILED_MESSAGE
    assert message.startswith("This document failed to process.")
    assert message != "The assistant is temporarily unavailable, please try again."


def test_failure_message_unknown_errors_are_generic_and_never_echo_text() -> None:
    errors: list[BaseException] = [
        RuntimeError("Zebra quartz policy marker 7731."),
        ScopeMismatchError("ns"),
        NotFoundError(),
        ValueError(),
    ]
    assert JOB_FAILED_MESSAGE.startswith("This document failed to process.")
    assert "Zebra" not in JOB_FAILED_MESSAGE
    for exc in errors:
        assert failure_message(exc) == JOB_FAILED_MESSAGE


def test_EV_05_mapping_is_a_closed_set_and_never_echoes_text() -> None:
    cases: list[tuple[BaseException, str]] = [
        (NoTextLayerError("Zebra quartz"), NO_TEXT_LAYER_MESSAGE),
        (UnreadableDocumentError("Zebra quartz"), UNREADABLE_DOCUMENT_MESSAGE),
        (
            UnreadableDocumentError(details={"cause": "no_text"}),
            UNREADABLE_DOCUMENT_MESSAGE,
        ),
        (UpstreamUnavailableError("Zebra quartz"), JOB_UPSTREAM_FAILED_MESSAGE),
        (NotFoundError("Zebra quartz"), JOB_FAILED_MESSAGE),
        (ScopeMismatchError("ns"), JOB_FAILED_MESSAGE),
        (StorageError("Zebra quartz"), JOB_FAILED_MESSAGE),
        (KeyError("Zebra quartz"), JOB_FAILED_MESSAGE),
        (Exception(), JOB_FAILED_MESSAGE),
    ]
    for exc, expected in cases:
        result = failure_message(exc)
        assert result in ALL_MESSAGES
        assert "Zebra" not in result
        assert result == expected
        if result != NO_TEXT_LAYER_MESSAGE:
            assert result.startswith("This document failed to process.")
    assert JOB_UPSTREAM_FAILED_MESSAGE != UpstreamUnavailableError.default_message


@pytest.mark.parametrize("message", [EMPTY_DOCUMENT_MESSAGE, UNREADABLE_DOCUMENT_MESSAGE])
def test_unreadable_known_messages_are_kept(message: str) -> None:
    assert failure_message(UnreadableDocumentError(message)) == message
