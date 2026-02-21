from __future__ import annotations
import os
import yaml
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

_config: Optional["Config"] = None


@dataclass
class ChannelConfig:
    id: str
    name: str
    stream_url: str
    enabled: bool = True


@dataclass
class Config:
    channels: List[ChannelConfig]
    database_path: Path
    audio_dir: Path
    whisper_model: str = "base.en"
    transcription_device: str = "cpu"
    transcription_threads: int = 4
    segment_duration: int = 60
    silence_threshold: str = "-35dB"
    silence_duration: float = 1.5
    min_speech_duration: float = 2.0
    keep_audio: bool = True
    vox_threshold: int = 300               # RMS level (0-32767) to open a recording
    vox_preroll_ms: int = 500              # ms of audio to include before speech trigger
    max_transmission_duration: float = 30.0  # hard cap per transmission (seconds)
    web_host: str = "0.0.0.0"
    web_port: int = 8081


def load_config(path: Path = None) -> Config:
    global _config
    if path is None:
        path = Path(__file__).parent.parent / "config.yaml"

    with open(path) as f:
        raw = yaml.safe_load(f)

    channels = [
        ChannelConfig(
            id=str(ch["id"]),
            name=ch["name"],
            stream_url=ch["stream_url"],
            enabled=ch.get("enabled", True),
        )
        for ch in raw.get("channels", [])
    ]

    _config = Config(
        channels=channels,
        database_path=Path(os.path.expanduser(
            raw.get("database_path", "~/broadcastify-transcriber/data.db")
        )),
        audio_dir=Path(os.path.expanduser(
            raw.get("audio_dir", "~/broadcastify-transcriber/audio/")
        )),
        whisper_model=raw.get("whisper_model", "base.en"),
        transcription_device=raw.get("transcription_device", "cpu"),
        transcription_threads=raw.get("transcription_threads", 4),
        segment_duration=raw.get("segment_duration", 60),
        silence_threshold=raw.get("silence_threshold", "-35dB"),
        silence_duration=raw.get("silence_duration", 1.5),
        min_speech_duration=raw.get("min_speech_duration", 2.0),
        keep_audio=raw.get("keep_audio", True),
        vox_threshold=raw.get("vox_threshold", 300),
        vox_preroll_ms=raw.get("vox_preroll_ms", 500),
        max_transmission_duration=raw.get("max_transmission_duration", 30.0),
        web_host=raw.get("web_host", "0.0.0.0"),
        web_port=raw.get("web_port", 8081),
    )
    return _config


def get_config() -> Config:
    if _config is None:
        return load_config()
    return _config
