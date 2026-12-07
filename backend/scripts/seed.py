"""Seed the first organization and its admin, then ingest the company documents (Backend Schema
section 8, steps 1 to 5).

Safe to re-run: existing rows are never changed and a known document is never uploaded again.
Run from ``backend/`` or ``/app``: ``python scripts/seed.py``. Reads SEED_ORG_NAME,
SEED_ADMIN_EMAIL and SEED_ADMIN_PASSWORD. After the accounts it creates the Pinecone index if it
is missing and ingests every file in ``seed_docs/`` through the ingestion service (see
``seed_documents.py``); Scanned_Notice.pdf is expected to fail. Exit code 1 names any other
file that failed.

``--demo-users`` adds user A and user B to the seed organization and a second organization
("Globex Corp") with user C; all demo users use SEED_ADMIN_PASSWORD. ``--reset`` first deletes
the Pinecone namespaces of the seed organization and the demo organization, then every database
row of both (not the stored files).
"""

import argparse
import asyncio
import dataclasses
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

_BACKEND_DIR = str(Path(__file__).resolve().parents[1])
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from sqlalchemy import delete, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import ConfigError, Settings, load_settings
from app.core.db import build_engine, build_sessionmaker
from app.core.errors import AppError
from app.core.logging import configure_logging
from app.core.scope import Scope
from app.core.security import hash_password
from app.models import (
    AuditLog,
    Chat,
    Document,
    Invite,
    Message,
    Organization,
    RefreshToken,
    UsageLog,
    User,
)
from app.models.enums import UserRole
from app.providers import get_vector_index
from app.providers.vectors import VectorIndex, VectorIndexSetupError
from app.repositories.vectors import VectorRepository
from scripts.seed_documents import DocumentsResult, format_table, run_documents
from scripts.seed_errors import SeedError

MIN_PASSWORD_LENGTH = 10
_SEED_LOCK_KEY = 0x45495345  # constant bigint key for the seed's advisory lock

DEMO_ORG_NAME = "Globex Corp"


class DemoOrg(StrEnum):
    PRIMARY = "primary"
    SECOND = "second"


@dataclass(frozen=True, slots=True)
class DemoUser:
    key: str
    org: DemoOrg
    email: str


DEMO_USERS: tuple[DemoUser, ...] = (
    DemoUser("user_a", DemoOrg.PRIMARY, "user_a@example.com"),
    DemoUser("user_b", DemoOrg.PRIMARY, "user_b@example.com"),
    DemoUser("user_c", DemoOrg.SECOND, "user_c@example.com"),
)

# Child tables first; every table in Base.metadata exactly once (a unit test enforces it).
RESET_DELETE_ORDER = (
    AuditLog,
    UsageLog,
    Message,
    Chat,
    Invite,
    RefreshToken,
    Document,
    User,
    Organization,
)


@dataclass(frozen=True, slots=True)
class SeedInput:
    org_name: str
    admin_email: str
    admin_password: str


@dataclass(frozen=True, slots=True)
class ResetResult:
    organizations_deleted: int
    users_deleted: int


@dataclass(frozen=True, slots=True)
class DemoUserResult:
    key: str
    email: str
    organization_name: str
    organization_id: uuid.UUID
    user_id: uuid.UUID
    created: bool
    role: UserRole


@dataclass(frozen=True, slots=True)
class SeedResult:
    organization_id: uuid.UUID
    organization_created: bool
    admin_id: uuid.UUID
    admin_email: str
    admin_created: bool
    admin_role: UserRole
    reset: ResetResult | None = None
    demo_users: tuple[DemoUserResult, ...] = ()
    reset_namespaces: tuple[str, ...] = ()


def normalize_seed_input(org_name: str, admin_email: str, admin_password: str) -> SeedInput:
    org = org_name.strip()
    if not 1 <= len(org) <= 200:
        raise SeedError("SEED_ORG_NAME must be 1 to 200 characters")
    email = admin_email.strip().lower()
    local, sep, domain = email.partition("@")
    if not 1 <= len(email) <= 320 or not sep or not local or not domain or "@" in domain:
        raise SeedError("SEED_ADMIN_EMAIL must be a valid email address (max 320 characters)")
    if len(admin_password) < MIN_PASSWORD_LENGTH:
        raise SeedError(f"SEED_ADMIN_PASSWORD must be at least {MIN_PASSWORD_LENGTH} characters")
    return SeedInput(org_name=org, admin_email=email, admin_password=admin_password)


def check_seed_options(
    data: SeedInput, *, reset: bool, demo_users: bool, is_production: bool
) -> None:
    """Refuse unsafe flag and config combinations before any DB access."""
    if is_production and (reset or demo_users):
        flag = "--reset" if reset else "--demo-users"
        raise SeedError(f"{flag} is refused when APP_ENV=production")
    if (reset or demo_users) and data.org_name.casefold() == DEMO_ORG_NAME.casefold():
        raise SeedError(
            f"SEED_ORG_NAME must differ from the demo organization name '{DEMO_ORG_NAME}'"
        )
    if demo_users and data.admin_email in {u.email for u in DEMO_USERS}:
        raise SeedError("SEED_ADMIN_EMAIL must not be one of the demo user emails")


async def _take_seed_lock(session: AsyncSession) -> None:
    # Serialize concurrent seed runs; the lock is released when the transaction ends.
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _SEED_LOCK_KEY})


async def _find_or_create_org(session: AsyncSession, name: str) -> tuple[Organization, bool]:
    org = await session.scalar(
        select(Organization)
        .where(Organization.name == name)
        .order_by(Organization.created_at, Organization.id)
        .limit(1)
    )
    if org is not None:
        return org, False
    org = Organization(name=name)
    session.add(org)
    await session.flush()
    return org, True


async def reset_seeded_orgs(session: AsyncSession, org_names: Sequence[str]) -> ResetResult:
    """Delete every row of the organizations named exactly in ``org_names`` (all duplicates)."""
    await _take_seed_lock(session)
    org_ids = list(
        await session.scalars(select(Organization.id).where(Organization.name.in_(org_names)))
    )
    if not org_ids:
        return ResetResult(0, 0)
    user_ids = list(await session.scalars(select(User.id).where(User.organization_id.in_(org_ids))))
    users_deleted = 0
    orgs_deleted = 0
    for model in RESET_DELETE_ORDER:
        if model is RefreshToken:
            stmt = delete(RefreshToken).where(RefreshToken.user_id.in_(user_ids))
        elif model is Organization:
            stmt = delete(Organization).where(Organization.id.in_(org_ids))
        else:
            stmt = delete(model).where(model.organization_id.in_(org_ids))  # type: ignore[union-attr]
        rowcount = int((await session.execute(stmt)).rowcount)  # type: ignore[attr-defined]
        if model is User:
            users_deleted = rowcount
        elif model is Organization:
            orgs_deleted = rowcount
    return ResetResult(organizations_deleted=orgs_deleted, users_deleted=users_deleted)


async def delete_seeded_namespaces(
    session: AsyncSession, org_names: Sequence[str], index: VectorIndex, *, dimension: int
) -> tuple[str, ...]:
    """Delete the Pinecone namespaces of the organizations named in ``org_names`` (all duplicates).

    Runs before any row delete, inside the reset transaction. The ``Scope`` is rebuilt from the
    organization's earliest user, as startup recovery does (there is no token); an organization
    without users cannot own vectors, so it is skipped. An exception propagates, the transaction
    rolls back and every row stays, so a re-run of ``--reset`` resumes.
    """
    await _take_seed_lock(session)
    orgs = list(
        await session.scalars(
            select(Organization)
            .where(Organization.name.in_(org_names))
            .order_by(Organization.created_at, Organization.id)
        )
    )
    deleted: list[str] = []
    repo = VectorRepository(session, index, dimension=dimension)
    for org in orgs:
        user = await session.scalar(
            select(User)
            .where(User.organization_id == org.id)
            .order_by(User.created_at, User.id)
            .limit(1)
        )
        if user is None:
            continue
        scope = Scope(org.id, user.id, UserRole(user.role))
        deleted.extend(await repo.delete_organization_namespaces(scope))
    return tuple(deleted)


async def seed_demo_users(
    session: AsyncSession, data: SeedInput, primary_org_id: uuid.UUID
) -> tuple[DemoUserResult, ...]:
    """Create user A, user B (seed org) and user C (demo org) if missing; never alter rows."""
    await _take_seed_lock(session)
    primary = await session.get(Organization, primary_org_id)
    if primary is None:
        raise SeedError("seed organization disappeared during the run")
    second, _ = await _find_or_create_org(session, DEMO_ORG_NAME)
    orgs = {DemoOrg.PRIMARY: primary, DemoOrg.SECOND: second}
    results: list[DemoUserResult] = []
    for demo in DEMO_USERS:
        org = orgs[demo.org]
        user = await session.scalar(
            select(User).where(User.organization_id == org.id, User.email == demo.email)
        )
        created = user is None
        if user is None:
            user = User(
                organization_id=org.id,
                email=demo.email,
                password_hash=hash_password(data.admin_password),
                role=UserRole.USER.value,
            )
            session.add(user)
            await session.flush()
        results.append(
            DemoUserResult(
                key=demo.key,
                email=demo.email,
                organization_name=org.name,
                organization_id=org.id,
                user_id=user.id,
                created=created,
                role=UserRole(user.role),
            )
        )
    return tuple(results)


async def seed_accounts(session: AsyncSession, data: SeedInput) -> SeedResult:
    """Create the organization and its admin if missing. The caller owns the transaction."""
    await _take_seed_lock(session)
    org, org_created = await _find_or_create_org(session, data.org_name)

    user = await session.scalar(
        select(User).where(User.organization_id == org.id, User.email == data.admin_email)
    )
    admin_created = user is None
    if user is None:
        user = User(
            organization_id=org.id,
            email=data.admin_email,
            password_hash=hash_password(data.admin_password),
            role=UserRole.ADMIN.value,
        )
        session.add(user)
        await session.flush()

    return SeedResult(
        organization_id=org.id,
        organization_created=org_created,
        admin_id=user.id,
        admin_email=data.admin_email,
        admin_created=admin_created,
        admin_role=UserRole(user.role),
    )


async def run(
    settings: Settings,
    *,
    reset: bool = False,
    demo_users: bool = False,
    vector_index: VectorIndex | None = None,
) -> SeedResult:
    data = normalize_seed_input(
        settings.seed_org_name,
        settings.seed_admin_email,
        settings.seed_admin_password.get_secret_value(),
    )
    check_seed_options(
        data, reset=reset, demo_users=demo_users, is_production=settings.is_production
    )
    index = vector_index
    own_index = reset and index is None
    if own_index:
        index = get_vector_index(settings)
    engine = build_engine(settings)
    sessionmaker = build_sessionmaker(engine)
    namespaces_deleted = False
    try:
        try:
            async with sessionmaker() as session, session.begin():
                names = [data.org_name, DEMO_ORG_NAME]
                namespaces: tuple[str, ...] = ()
                reset_result = None
                if reset:
                    assert index is not None
                    namespaces = await delete_seeded_namespaces(
                        session, names, index, dimension=settings.embedding_dim
                    )
                    namespaces_deleted = True
                    reset_result = await reset_seeded_orgs(session, names)
                accounts = await seed_accounts(session, data)
                demo = (
                    await seed_demo_users(session, data, accounts.organization_id)
                    if demo_users
                    else ()
                )
                return dataclasses.replace(
                    accounts, reset=reset_result, demo_users=demo, reset_namespaces=namespaces
                )
        except (SQLAlchemyError, OSError) as exc:
            if namespaces_deleted:
                # The database rolled back (rows say ready) but the vectors are gone for good.
                raise SeedError(
                    "vector namespaces were already deleted but the database reset failed; "
                    "re-run with --reset"
                ) from exc
            raise
    finally:
        await engine.dispose()
        if own_index and index is not None:
            await index.aclose()


def report_documents(settings: Settings, docs: DocumentsResult) -> int:
    """Print the index line, the table and one stderr line per failed file. Returns the exit code."""
    state = "created" if docs.index_created else "already exists"
    print(f'pinecone index "{settings.pinecone_index}" {state}')
    print("documents:")
    print(format_table(docs))
    for row in docs.rows:
        if row.outcome == "failed":
            print(f"seed: {row.file} failed: {row.note}", file=sys.stderr)
    return 1 if docs.failed_files else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Create the seed organization and first admin if they are missing."
    )
    parser.add_argument(
        "--demo-users",
        action="store_true",
        help="also create user A and user B in the seed organization and a second "
        f"organization '{DEMO_ORG_NAME}' with user C",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="first delete every row of the seed organization and the demo organization",
    )
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    configure_logging(settings.log_level, stream=sys.stderr)
    try:
        return _main(settings, args)
    except SeedError as exc:
        print(f"seed: {exc}", file=sys.stderr)
        return 1
    except VectorIndexSetupError as exc:
        hint = "; some vector namespaces may already be deleted, re-run with --reset"
        print(f"seed: {exc}{hint if args.reset else ''}", file=sys.stderr)
        return 1
    except AppError as exc:
        print(
            f"seed: vector store or embedding service unavailable ({exc.code}); "
            f"re-run{' with --reset' if args.reset else ''} to resume",
            file=sys.stderr,
        )
        return 1
    except (SQLAlchemyError, OSError) as exc:
        print(
            f"seed: database error ({type(exc).__name__}); "
            "is the db running and migrated (alembic upgrade head)?",
            file=sys.stderr,
        )
        return 1


def _main(settings: Settings, args: argparse.Namespace) -> int:
    result = asyncio.run(run(settings, reset=args.reset, demo_users=args.demo_users))

    if result.reset is not None:
        print(
            f"reset: removed {result.reset.organizations_deleted} organization(s) "
            f"and {result.reset.users_deleted} user(s)"
        )
        print(f"reset: deleted {len(result.reset_namespaces)} vector namespace(s)")
    org_state = "created" if result.organization_created else "already exists"
    print(f'organization "{settings.seed_org_name.strip()}" {org_state} ({result.organization_id})')
    print(f"admin {result.admin_email} {'created' if result.admin_created else 'already exists'}")
    for demo in result.demo_users:
        print(
            f'user {demo.email} in "{demo.organization_name}" '
            f"{'created' if demo.created else 'already exists'}"
        )
        if demo.role != UserRole.USER:
            print(
                f"seed: {demo.email} exists with role '{demo.role.value}'; left unchanged",
                file=sys.stderr,
            )
    if result.admin_role != UserRole.ADMIN:
        print(
            f"seed: {result.admin_email} exists in this organization with role "
            f"'{result.admin_role.value}'; it was not promoted to admin",
            file=sys.stderr,
        )
        return 1
    docs = asyncio.run(run_documents(settings, result))
    return report_documents(settings, docs)


if __name__ == "__main__":
    sys.exit(main())
