from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base

if TYPE_CHECKING:
    from app.users.models import User

type JSONValue = dict[str, Any] | list[Any] | str | int | float | bool


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(
        String(100),
        primary_key=True,
    )
    value: Mapped[JSONValue] = mapped_column(
        JSONB,
        nullable=False,
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "users.user_id",
            ondelete="SET NULL"
        ),
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    updated_by_user: Mapped[User | None] = relationship(
        "User",
        foreign_keys=[updated_by],
        lazy="raise",
    )

    def __repr__(self) -> str:
        return f"<AppSetting(key={self.key!r})>"


class AuditLog(Base):
    __tablename__ = "audit_logs"

    audit_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.user_id", ondelete="SET NULL"),
        nullable=True,
    )
    action: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    entity_type: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    entity_id: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
    )
    details: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB,
        nullable=True,
    )
    ip_address: Mapped[str | None] = mapped_column(
        String(45),  # Достатньо для IPv4 та IPv6
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    actor: Mapped[User | None] = relationship(
        "User",
        foreign_keys=[actor_id],
        lazy="raise",
    )

    __table_args__ = (
        Index(
            "idx_audit_logs_created_at",
            text("created_at DESC"),
        ),
        Index(
            "idx_audit_logs_actor_created_at",
            "actor_id",
            text("created_at DESC"),
        ),
        Index(
            "idx_audit_logs_entity",
            "entity_type",
            "entity_id",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<AuditLog(audit_id={self.audit_id!r}, "
            f"action={self.action!r}, "
            f"entity_type={self.entity_type!r})>"
        )
