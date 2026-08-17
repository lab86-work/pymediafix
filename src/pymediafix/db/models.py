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
LayoutStatus = Literal["standard", "non-standard"]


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

    folder_metadata: Mapped[list[FolderMetadata]] = relationship(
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
    # Jellyfin-style metadata sidecar files, relative to the library root.
    nfo_path: Mapped[str | None] = mapped_column(String(4096), nullable=True)
    image_path: Mapped[str | None] = mapped_column(String(4096), nullable=True)
    # Whether the file sits at RootFolder/ShowName/Season/<file> (shows) or
    # RootFolder/<file> (movies). "standard" | "non-standard".
    layout_status: Mapped[str] = mapped_column(String(16), default="standard")  # LayoutStatus
    last_probed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    library: Mapped[Library] = relationship(back_populates="files")
    streams: Mapped[list[MediaStream]] = relationship(
        back_populates="media_file", cascade="all, delete-orphan", passive_deletes=True
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<MediaFile {self.rel_path!r} status={self.status!r}>"


class MediaStream(Base):
    """A single container stream (audio/video/subtitle) probed by ffprobe.

    ``stream_index`` is the container-level index (0-based); ``default`` and
    ``forced`` mirror ffprobe's ``disposition`` flags, which only exist in some
    containers (MKV, MP4). Audio carries ``channels``/``channel_layout``;
    video carries ``width``/``height``.
    """

    __tablename__ = "media_streams"
    __table_args__ = (
        UniqueConstraint("media_file_id", "stream_index", name="uq_stream_file_index"),
        Index("ix_stream_file_type", "media_file_id", "stream_type"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    media_file_id: Mapped[int] = mapped_column(
        ForeignKey("media_files.id", ondelete="CASCADE"), index=True
    )
    stream_index: Mapped[int] = mapped_column()  # 0-based, as reported by ffprobe
    stream_type: Mapped[str] = mapped_column(String(16))  # "audio" | "video" | "subtitle" | ...
    codec: Mapped[str | None] = mapped_column(String(64), nullable=True)
    codec_long_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    title: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    channels: Mapped[int | None] = mapped_column(nullable=True)  # audio only
    channel_layout: Mapped[str | None] = mapped_column(String(64), nullable=True)  # e.g. 5.1
    sample_rate: Mapped[int | None] = mapped_column(nullable=True)  # audio, Hz
    width: Mapped[int | None] = mapped_column(nullable=True)  # video only
    height: Mapped[int | None] = mapped_column(nullable=True)  # video only
    default: Mapped[bool] = mapped_column(default=False)  # disposition.default
    forced: Mapped[bool] = mapped_column(default=False)  # disposition.forced
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    media_file: Mapped[MediaFile] = relationship(back_populates="streams")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<MediaStream #{self.stream_index} {self.stream_type} {self.codec}>"


class FolderMetadata(Base):
    """NFO / artwork files that belong to a show or season folder.

    Mirrors the Jellyfin layout: ``tvshow.nfo``, ``poster`` and ``fanart``
    live directly in a show folder; ``season.nfo`` and ``poster`` live in a
    ``Season XX`` sub-folder. ``image_path`` holds the preferred poster; other
    artwork (fanart etc.) is stored in ``image_path_extra``.
    """

    __tablename__ = "folder_metadata"
    __table_args__ = (
        UniqueConstraint("library_id", "level", "rel_path", name="uq_folder_lib_level_relpath"),
        Index("ix_folder_library_status", "library_id", "level", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(
        ForeignKey("libraries.id", ondelete="CASCADE"), index=True
    )
    level: Mapped[str] = mapped_column(String(16))  # "show" | "season"
    rel_path: Mapped[str] = mapped_column(String(4096))  # relative folder path
    name: Mapped[str] = mapped_column(String(1024))  # show or season folder name
    nfo_path: Mapped[str | None] = mapped_column(String(4096), nullable=True)
    image_path: Mapped[str | None] = mapped_column(String(4096), nullable=True)
    image_path_extra: Mapped[str | None] = mapped_column(String(4096), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="present")  # FileStatus
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    library: Mapped[Library] = relationship(back_populates="folder_metadata")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<FolderMetadata {self.rel_path!r} level={self.level!r} status={self.status!r}>"


def media_type_of(value: str) -> MediaType:
    if value not in ("movie", "show"):
        raise ValueError(f"invalid media type: {value!r}")
    return value  # type: ignore[return-value]


def status_of(value: str) -> FileStatus:
    if value not in ("present", "missing"):
        raise ValueError(f"invalid file status: {value!r}")
    return value  # type: ignore[return-value]
