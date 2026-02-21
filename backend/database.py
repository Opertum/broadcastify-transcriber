from __future__ import annotations
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

_NY = ZoneInfo("America/New_York")
from typing import Optional, List, Tuple

from sqlalchemy import (
    Column, Integer, String, Float, DateTime, Text, Boolean,
    ForeignKey, select, func, desc, update,
)
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


class Channel(Base):
    __tablename__ = "channels"

    id         = Column(String, primary_key=True)
    name       = Column(String, nullable=False)
    stream_url = Column(String, nullable=False)
    enabled    = Column(Boolean, default=True)
    last_seen  = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(_NY))


class Transmission(Base):
    __tablename__ = "transmissions"

    id                   = Column(Integer, primary_key=True, autoincrement=True)
    channel_id           = Column(String, ForeignKey("channels.id"), nullable=False, index=True)
    filename             = Column(String, nullable=False, unique=True)
    filepath             = Column(String, nullable=False)
    timestamp            = Column(DateTime, nullable=False, index=True)
    duration             = Column(Float, nullable=True)
    transcription        = Column(Text, nullable=True)
    transcription_status = Column(String, default="pending", index=True)
    created_at           = Column(DateTime, default=lambda: datetime.now(_NY))


_engine = None
_session_factory = None


async def init_db(database_path: Path) -> None:
    global _engine, _session_factory
    database_path.parent.mkdir(parents=True, exist_ok=True)
    url = f"sqlite+aiosqlite:///{database_path}"
    _engine = create_async_engine(url, echo=False)
    _session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


def get_session() -> AsyncSession:
    return _session_factory()


# ── Channel operations ────────────────────────────────────────────────────────

async def upsert_channel(channel_id: str, name: str, stream_url: str) -> Channel:
    """Insert channel if not present; update name/stream_url if it exists."""
    async with get_session() as session:
        result = await session.execute(
            select(Channel).where(Channel.id == channel_id)
        )
        channel = result.scalar_one_or_none()
        if channel is None:
            channel = Channel(id=channel_id, name=name, stream_url=stream_url)
            session.add(channel)
        else:
            channel.name       = name
            channel.stream_url = stream_url
        await session.commit()
        await session.refresh(channel)
    return channel


async def update_channel_last_seen(channel_id: str) -> None:
    async with get_session() as session:
        await session.execute(
            update(Channel)
            .where(Channel.id == channel_id)
            .values(last_seen=datetime.now(_NY))
        )
        await session.commit()


async def get_channels() -> List[dict]:
    """Return all channels with per-channel transmission counts."""
    async with get_session() as session:
        result = await session.execute(
            select(
                Channel.id,
                Channel.name,
                Channel.stream_url,
                Channel.enabled,
                Channel.last_seen,
                func.count(Transmission.id).label("transmission_count"),
            )
            .outerjoin(Transmission, Transmission.channel_id == Channel.id)
            .group_by(Channel.id)
            .order_by(Channel.name)
        )
        rows = result.all()
    return [
        {
            "id": r.id,
            "name": r.name,
            "stream_url": r.stream_url,
            "enabled": r.enabled,
            "last_seen": r.last_seen,
            "transmission_count": r.transmission_count,
        }
        for r in rows
    ]


# ── Transmission operations ───────────────────────────────────────────────────

async def create_transmission(
    channel_id: str,
    filename: str,
    filepath: str,
    timestamp: datetime,
    duration: Optional[float] = None,
) -> Transmission:
    tx = Transmission(
        channel_id=channel_id,
        filename=filename,
        filepath=filepath,
        timestamp=timestamp,
        duration=duration,
        transcription_status="pending",
    )
    async with get_session() as session:
        session.add(tx)
        await session.commit()
        await session.refresh(tx)
    return tx


async def transmission_exists(filename: str) -> bool:
    async with get_session() as session:
        result = await session.execute(
            select(Transmission.id).where(Transmission.filename == filename)
        )
        return result.scalar() is not None


async def get_transmissions(
    page: int = 1,
    limit: int = 50,
    channel_id: Optional[str] = None,
    search: Optional[str] = None,
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
) -> Tuple[List[Transmission], int]:
    async with get_session() as session:
        query       = select(Transmission)
        count_query = select(func.count(Transmission.id))

        filters = []
        if channel_id:
            filters.append(Transmission.channel_id == channel_id)
        if search:
            filters.append(Transmission.transcription.ilike(f"%{search}%"))
        if date_from:
            filters.append(Transmission.timestamp >= date_from)
        if date_to:
            filters.append(Transmission.timestamp <= date_to)

        if filters:
            from sqlalchemy import and_
            combined    = and_(*filters)
            query       = query.where(combined)
            count_query = count_query.where(combined)

        total_result = await session.execute(count_query)
        total        = total_result.scalar()

        query  = query.order_by(desc(Transmission.timestamp))
        query  = query.offset((page - 1) * limit).limit(limit)
        result = await session.execute(query)
        transmissions = list(result.scalars().all())

    return transmissions, total


async def get_transmission(tx_id: int) -> Optional[Transmission]:
    async with get_session() as session:
        result = await session.execute(
            select(Transmission).where(Transmission.id == tx_id)
        )
        return result.scalar_one_or_none()


async def update_transcription(
    tx_id: int,
    transcription: Optional[str],
    status: str = "done",
) -> Optional[Transmission]:
    async with get_session() as session:
        result = await session.execute(
            select(Transmission).where(Transmission.id == tx_id)
        )
        tx = result.scalar_one_or_none()
        if tx:
            tx.transcription        = transcription
            tx.transcription_status = status
            await session.commit()
            await session.refresh(tx)
    return tx


async def get_pending_transmissions() -> List[Transmission]:
    """Return transmissions needing transcription — for startup recovery."""
    async with get_session() as session:
        result = await session.execute(
            select(Transmission)
            .where(Transmission.transcription_status.in_(["pending", "processing"]))
            .order_by(Transmission.timestamp)
        )
        return list(result.scalars().all())


async def get_stats() -> dict:
    today = datetime.now(_NY).date()
    async with get_session() as session:
        total_result = await session.execute(select(func.count(Transmission.id)))
        total = total_result.scalar()

        today_result = await session.execute(
            select(func.count(Transmission.id)).where(
                func.date(Transmission.timestamp) == today.isoformat()
            )
        )
        today_count = today_result.scalar()

        pending_result = await session.execute(
            select(func.count(Transmission.id)).where(
                Transmission.transcription_status.in_(["pending", "processing"])
            )
        )
        pending = pending_result.scalar()

        channel_count_result = await session.execute(
            select(func.count(Channel.id))
        )
        channel_count = channel_count_result.scalar()

    return {
        "total_transmissions": total,
        "transmissions_today": today_count,
        "pending_transcription": pending,
        "channel_count": channel_count,
    }
