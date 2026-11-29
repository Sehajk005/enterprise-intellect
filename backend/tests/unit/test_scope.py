"""Unit tests for 1.2.3: the Scope value object."""

import dataclasses
import uuid
from typing import Any

import pytest

from app.core.scope import Scope
from app.models.enums import UserRole


# S1
def test_scope_holds_ids_and_role() -> None:
    org_id, user_id = uuid.uuid4(), uuid.uuid4()

    scope = Scope(organization_id=org_id, user_id=user_id, role=UserRole.USER)
    twin = Scope(organization_id=org_id, user_id=user_id, role=UserRole.USER)

    assert scope.organization_id == org_id
    assert scope.user_id == user_id
    assert scope.role is UserRole.USER
    assert scope == twin
    assert hash(scope) == hash(twin)


# S2
def test_scope_is_frozen() -> None:
    scope = Scope(organization_id=uuid.uuid4(), user_id=uuid.uuid4(), role=UserRole.USER)

    with pytest.raises(dataclasses.FrozenInstanceError):
        scope.organization_id = uuid.uuid4()  # type: ignore[misc]


# S3
@pytest.mark.parametrize("field", ["organization_id", "user_id"])
@pytest.mark.parametrize(
    "bad",
    [None, "6f1c2a4e-9b7d-4c1a-8f3e-2d5b6a7c8e90", 987654321],
    ids=["none", "uuid-string", "int"],
)
def test_scope_rejects_non_uuid_ids(field: str, bad: object) -> None:
    kwargs: dict[str, Any] = {
        "organization_id": uuid.uuid4(),
        "user_id": uuid.uuid4(),
        "role": UserRole.USER,
    }
    kwargs[field] = bad

    with pytest.raises(TypeError) as exc:
        Scope(**kwargs)

    assert field in str(exc.value)
    assert str(bad) not in str(exc.value)


# S4
def test_scope_role_normalised_and_validated() -> None:
    org_id, user_id = uuid.uuid4(), uuid.uuid4()

    scope = Scope(organization_id=org_id, user_id=user_id, role="admin")  # type: ignore[arg-type]

    assert scope.role is UserRole.ADMIN
    with pytest.raises(ValueError):
        Scope(organization_id=org_id, user_id=user_id, role="superadmin")  # type: ignore[arg-type]
