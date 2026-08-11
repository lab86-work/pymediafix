"""SQLAlchemy ORM models.

A :class:`Library` points at a single root folder that contains either movies
or shows, never both. Every media file found under a library is recorded as a
:class:`MediaFile` with its relative path, size and mtime so that subsequent
scans can cheaply detect changes.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

MediaType = Literal["movie", "show"]
FileStatus = Literal["present", "missing"]


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Library(Base):
    __tablename__ = "libraries"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    root_path: Mapped[str] = mapped_column(String(4096), unique=True)
    media_type: Mapped[str] = mapped_column(String(16))  # "movie" | "show"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    files: Mapped[list[MediaFile]] = relationship(
        back_populates="library", cascade="all, delete-orphan", passive_deletes=True
    )


class MediaFile(Base):
    __tablename__ = "media_files"
    __table_args__ = (
        UniqueConstraint("library_id", "rel_path", name="uq_media_library_relpath"),
        Index("ix_media_library_status", "library_id", "status"),
        Index("ix_media_library_dir", "library_id", "parent_dir"),
        Index("ix_media_library_ext", "library_id", "extension"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(
        ForeignKey("libraries.id", ondelete="CASCADE"), index=True
    )
    path: Mapped[str] = mapped_column(String(4096))  # absolute path
    rel_path: Mapped[str] = mapped_column(String(4096))  # relative to library root
    parent_dir: Mapped[str] = mapped_column(String(4096))  # relative dir ("" for root)
    filename: Mapped[str] = mapped_column(String(1024))
    extension: Mapped[str] = mapped_column(String(32))  # lower-case, with dot
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    mtime: Mapped[float] = mapped_column(BigInteger, default=0)  # epoch seconds
    status: Mapped[str] = mapped_column(String(16), default="present")  # FileStatus
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    library: Mapped[Library] = relationship(back_populates="files")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<MediaFile {self.rel_path!r} status={self.status!r}>"


def media_type_of(value: str) -> MediaType:
    if value not in ("movie", "show"):
        raise ValueError(f"invalid media type: {value!r}")
    return value  # type: ignore[return-value]


def status_of(value: str) -> FileStatus:
    if value not in ("present", "missing"):
        raise ValueError(f"invalid file status: {value!r}")
    return value  # type: ignore[return-value]
