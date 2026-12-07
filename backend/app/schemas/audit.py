"""``audit_log.detail`` shapes of the document actions (Backend Schema section 5).

Each model is validated here and dumped with ``model_dump(mode="json")`` before it is written.
"""

import uuid

from pydantic import BaseModel, ConfigDict


class _Detail(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DocUploadDetail(_Detail):
    filename: str


class DocReplaceDetail(_Detail):
    filename: str
    old_version: int
    new_version: int
    old_document_id: uuid.UUID


class DocRetryDetail(_Detail):
    filename: str
    version: int


class DocDeleteDetail(_Detail):
    filename: str
    version: int
