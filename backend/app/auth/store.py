"""Users and their access tokens (M16).

A user is a name and one access token. The token is random (256 bits) and
shown once, when the user is created; only its SHA-256 hash is stored, so a
copy of the database lets nobody sign in. A lost token is replaced with
:meth:`UserStore.new_token`, which ends the old one.

Users are created from the command line (``python -m app.cli users add``);
the API has no way to create one.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import Boolean, Column, DateTime, String, create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.models import Base

TOKEN_PREFIX = "af_"
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


class UserRow(Base):
    __tablename__ = "users"

    id = Column(String(64), primary_key=True)
    name = Column(String(64), nullable=False, unique=True)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    disabled = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)


@dataclass(frozen=True)
class User:
    id: str
    name: str
    disabled: bool = False

    @classmethod
    def _from_row(cls, row: UserRow) -> "User":
        return cls(id=row.id, name=row.name, disabled=bool(row.disabled))


class UserExists(ValueError):
    pass


class UserNotFound(KeyError):
    pass


class UserStore:
    def __init__(self, url: str) -> None:
        kwargs: dict[str, Any] = {}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
            if url in ("sqlite://", "sqlite:///:memory:"):
                kwargs["poolclass"] = StaticPool
        self._engine = create_engine(url, **kwargs)
        self._sessions = sessionmaker(bind=self._engine, expire_on_commit=False)
        Base.metadata.create_all(self._engine, tables=[UserRow.__table__])

    def dispose(self) -> None:
        self._engine.dispose()

    def create(self, name: str) -> tuple[User, str]:
        """A new user and their token. The token is not kept: hand it over now."""
        if not NAME_PATTERN.match(name):
            raise ValueError("A user name is 1-64 letters, digits, '.', '_' or '-'.")
        token = new_token()
        try:
            with self._sessions.begin() as s:
                row = UserRow(id=str(uuid4()), name=name, token_hash=token_hash(token), disabled=False)
                s.add(row)
                s.flush()
                return User._from_row(row), token
        except IntegrityError as exc:
            raise UserExists(name) from exc

    def by_token(self, token: str) -> User | None:
        """The enabled user with this token, or None."""
        if not token or not token.startswith(TOKEN_PREFIX) or len(token) > 200:
            return None
        with self._sessions() as s:
            row = s.scalars(select(UserRow).where(UserRow.token_hash == token_hash(token))).first()
            if row is None or row.disabled:
                return None
            return User._from_row(row)

    def by_name(self, name: str) -> User | None:
        with self._sessions() as s:
            row = s.scalars(select(UserRow).where(UserRow.name == name)).first()
            return User._from_row(row) if row is not None else None

    def list_users(self) -> list[User]:
        with self._sessions() as s:
            return [User._from_row(r) for r in s.scalars(select(UserRow).order_by(UserRow.created_at))]

    def set_disabled(self, name: str, disabled: bool) -> User:
        with self._sessions.begin() as s:
            row = s.scalars(select(UserRow).where(UserRow.name == name)).first()
            if row is None:
                raise UserNotFound(name)
            row.disabled = disabled
            return User._from_row(row)

    def new_token(self, name: str) -> str:
        """Replace the user's token; the old one stops working at once."""
        token = new_token()
        with self._sessions.begin() as s:
            row = s.scalars(select(UserRow).where(UserRow.name == name)).first()
            if row is None:
                raise UserNotFound(name)
            row.token_hash = token_hash(token)
        return token


_store: UserStore | None = None
_lock = threading.Lock()


def get_user_store() -> UserStore:
    global _store
    with _lock:
        if _store is None:
            from app.core.config import settings

            _store = UserStore(settings.DATABASE_URL)
        return _store


def set_user_store(store: UserStore | None) -> None:
    global _store
    with _lock:
        _store = store
