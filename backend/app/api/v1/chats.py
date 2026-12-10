"""Chat routes (TRD 9): thin; one service call each, scoped to the token's user."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Response

from app.core.deps import ChatServiceDep, CurrentUserDep, MessageStreamServiceDep
from app.core.sse import EventStreamResponse
from app.models.enums import ChatMode
from app.schemas.chats import (
    ChatCreateIn,
    ChatDetailOut,
    ChatModeLiteral,
    ChatRenameIn,
    ChatSummaryOut,
    MessageIn,
)

router = APIRouter(prefix="/chats", tags=["chats"])


@router.get("", response_model=list[ChatSummaryOut])
async def list_chats(
    current: CurrentUserDep,
    service: ChatServiceDep,
    mode: Annotated[ChatModeLiteral, Query()],
) -> list[ChatSummaryOut]:
    return await service.list_chats(current.scope, ChatMode(mode))


@router.post("", status_code=201, response_model=ChatSummaryOut)
async def create_chat(
    current: CurrentUserDep,
    service: ChatServiceDep,
    body: ChatCreateIn | None = None,
) -> ChatSummaryOut:
    return await service.create_kb_chat(current.scope)


@router.get("/{chat_id}", response_model=ChatDetailOut)
async def get_chat(
    chat_id: uuid.UUID, current: CurrentUserDep, service: ChatServiceDep
) -> ChatDetailOut:
    return await service.get_chat(current.scope, chat_id)


@router.patch("/{chat_id}", response_model=ChatSummaryOut)
async def rename_chat(
    chat_id: uuid.UUID,
    body: ChatRenameIn,
    current: CurrentUserDep,
    service: ChatServiceDep,
) -> ChatSummaryOut:
    return await service.rename_chat(current.scope, chat_id, body.title)


@router.delete("/{chat_id}", status_code=204, response_class=Response)
async def delete_chat(chat_id: uuid.UUID, current: CurrentUserDep, service: ChatServiceDep) -> None:
    await service.delete_chat(current.scope, chat_id)


@router.post(
    "/{chat_id}/messages",
    response_class=EventStreamResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def send_message(
    chat_id: uuid.UUID,
    body: MessageIn,
    current: CurrentUserDep,
    service: MessageStreamServiceDep,
) -> EventStreamResponse:
    # start() runs the ownership checks first, so a 404/409 is plain JSON, not a stream.
    events = await service.start(current.scope, chat_id, body.content)
    return EventStreamResponse(events)
