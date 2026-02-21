from __future__ import annotations
from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel, computed_field


class TransmissionResponse(BaseModel):
    id: int
    channel_id: str
    filename: str
    timestamp: datetime
    duration: Optional[float] = None
    transcription: Optional[str] = None
    transcription_status: str
    created_at: datetime

    @computed_field
    @property
    def audio_url(self) -> str:
        return f"/audio/{self.filename}"

    model_config = {"from_attributes": True}


class TransmissionListResponse(BaseModel):
    transmissions: List[TransmissionResponse]
    total: int
    page: int
    limit: int


class ChannelResponse(BaseModel):
    id: str
    name: str
    stream_url: str
    enabled: bool
    last_seen: Optional[datetime] = None
    transmission_count: int = 0

    model_config = {"from_attributes": True}


class StatsResponse(BaseModel):
    total_transmissions: int
    transmissions_today: int
    pending_transcription: int
    channel_count: int
