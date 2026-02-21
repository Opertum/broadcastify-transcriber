from __future__ import annotations
import asyncio
import collections
import logging
import math
import struct
import wave
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

_NY = ZoneInfo("America/New_York")

from .config import get_config, ChannelConfig
from . import database as db
from .models import TransmissionResponse
from .transcriber import transcription_queue

logger = logging.getLogger(__name__)

# Raw PCM parameters — Whisper's native rate, saves a re-sample step
SAMPLE_RATE   = 16000   # Hz
NUM_CHANNELS  = 1       # mono
SAMPLE_WIDTH  = 2       # bytes (16-bit)
CHUNK_MS      = 100     # process audio in 100ms windows
CHUNK_SAMPLES = SAMPLE_RATE * CHUNK_MS // 1000   # 1600 samples per chunk
CHUNK_BYTES   = CHUNK_SAMPLES * SAMPLE_WIDTH      # 3200 bytes per chunk


def _calc_rms(data: bytes) -> float:
    """RMS amplitude of raw signed 16-bit little-endian PCM."""
    n = len(data) // 2
    if n == 0:
        return 0.0
    samples = struct.unpack_from(f"<{n}h", data)
    return math.sqrt(sum(s * s for s in samples) / n)


def _write_wav(path: Path, pcm_data: bytes) -> None:
    """Write raw PCM bytes to a WAV file."""
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(NUM_CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm_data)


async def _save_and_queue(
    chunks: list[bytes],
    channel: ChannelConfig,
    capture_time: datetime,
    ws_manager,
) -> None:
    """Write speech buffer to WAV, insert into DB, broadcast, queue for transcription."""
    config = get_config()
    loop   = asyncio.get_running_loop()

    ms  = capture_time.microsecond // 1000
    ts  = capture_time.strftime("%Y%m%d_%H%M%S") + f"_{ms:03d}"
    filename = f"{channel.id}_{ts}.wav"
    filepath = config.audio_dir / filename

    if await db.transmission_exists(filename):
        return

    pcm_data = b"".join(chunks)
    duration = len(pcm_data) / (SAMPLE_RATE * NUM_CHANNELS * SAMPLE_WIDTH)

    await loop.run_in_executor(None, _write_wav, filepath, pcm_data)

    tx = await db.create_transmission(
        channel_id=channel.id,
        filename=filename,
        filepath=str(filepath),
        timestamp=capture_time,
        duration=duration,
    )

    tx_data = TransmissionResponse.model_validate(tx)
    await ws_manager.broadcast({
        "type": "transmission_new",
        "data": tx_data.model_dump(mode="json"),
    })
    await transcription_queue.put(tx.id)
    logger.info(f"[{channel.id}] Queued #{tx.id}: {filename} ({duration:.1f}s)")


async def _calibrate(proc, channel_id: str, base_threshold: int, calibration_secs: int = 5) -> int:
    """
    Sample the stream for calibration_secs seconds, calculate the 90th-percentile
    RMS of the noise floor, and return a threshold set to 3x that value.
    Falls back to base_threshold if calibration produces a lower result.
    """
    n_chunks = calibration_secs * 1000 // CHUNK_MS
    rms_values = []

    logger.info(f"[{channel_id}] Calibrating noise floor ({calibration_secs}s)…")
    for _ in range(n_chunks):
        try:
            chunk = await asyncio.wait_for(
                proc.stdout.readexactly(CHUNK_BYTES), timeout=5
            )
            rms_values.append(_calc_rms(chunk))
        except (asyncio.TimeoutError, asyncio.IncompleteReadError):
            break

    if not rms_values:
        return base_threshold

    rms_values.sort()
    # 90th percentile excludes brief noise spikes / any speech during calibration
    p90 = rms_values[int(len(rms_values) * 0.90)]
    calibrated = max(base_threshold, int(p90 * 3))
    logger.info(f"[{channel_id}] Noise floor p90={p90:.0f} RMS → threshold={calibrated}")
    return calibrated


async def capture_channel(channel: ChannelConfig, ws_manager) -> None:
    """
    VOX-style capture loop.

    Streams raw PCM from ffmpeg, measures RMS per 100ms chunk, and:
      - Auto-calibrates the threshold against the live noise floor on each connect
      - Opens a recording when RMS exceeds the calibrated threshold
      - Closes (and queues) the recording after silence_duration seconds of quiet
      - Discards recordings shorter than min_speech_duration
      - Prepends vox_preroll_ms of audio before the trigger (catches first syllable)
    """
    config = get_config()

    silence_chunks    = int(config.silence_duration * 1000 / CHUNK_MS)
    min_speech_chunks = int(config.min_speech_duration * 1000 / CHUNK_MS)
    max_speech_chunks = int(config.max_transmission_duration * 1000 / CHUNK_MS)
    preroll_chunks    = int(config.vox_preroll_ms / CHUNK_MS)

    backoff = 5

    logger.info(f"[{channel.id}] VOX capture starting — "
                f"silence={config.silence_duration}s, preroll={config.vox_preroll_ms}ms")

    while True:
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg",
                "-reconnect", "1",
                "-reconnect_streamed", "1",
                "-reconnect_delay_max", "5",
                "-i", channel.stream_url,
                "-af", "pan=mono|c0=FL",  # pick left channel; avoids mixing when stereo feeds carry different content per channel
                "-ar", str(SAMPLE_RATE),
                "-ac", str(NUM_CHANNELS),
                "-f", "s16le",   # raw signed 16-bit little-endian PCM → stdout
                "-",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )

            # Calibrate threshold against this stream's actual noise floor
            threshold = await _calibrate(proc, channel.id, config.vox_threshold)

            in_speech     = False
            speech_chunks: list[bytes] = []
            silence_count = 0
            speech_count  = 0
            capture_time: datetime | None = None
            preroll: collections.deque[bytes] = collections.deque(maxlen=preroll_chunks)

            logger.info(f"[{channel.id}] Listening for speech…")
            backoff = 5  # reset on successful connect

            while True:
                try:
                    chunk = await asyncio.wait_for(
                        proc.stdout.readexactly(CHUNK_BYTES),
                        timeout=15,
                    )
                except asyncio.IncompleteReadError:
                    logger.warning(f"[{channel.id}] Stream ended")
                    break
                except asyncio.TimeoutError:
                    logger.warning(f"[{channel.id}] No data for 15s, reconnecting")
                    break

                rms       = _calc_rms(chunk)
                is_speech = rms > threshold

                if not in_speech:
                    preroll.append(chunk)
                    if is_speech:
                        in_speech     = True
                        capture_time  = datetime.now(_NY)
                        speech_chunks = list(preroll)  # pre-roll catches first syllable
                        silence_count = 0
                        speech_count  = 1
                        logger.debug(f"[{channel.id}] ▶ TX open (RMS={rms:.0f})")
                else:
                    speech_chunks.append(chunk)
                    if is_speech:
                        silence_count = 0
                        speech_count += 1
                    else:
                        silence_count += 1

                    end_tx = (
                        silence_count >= silence_chunks or
                        len(speech_chunks) >= max_speech_chunks
                    )

                    if end_tx:
                        reason = "silence" if silence_count >= silence_chunks else "max length"
                        logger.debug(f"[{channel.id}] ■ TX close ({reason}, "
                                     f"{speech_count} speech chunks)")

                        if speech_count >= min_speech_chunks:
                            asyncio.create_task(
                                _save_and_queue(speech_chunks, channel, capture_time, ws_manager)
                            )
                        # else too short — discard silently

                        in_speech     = False
                        speech_chunks = []
                        silence_count = 0
                        speech_count  = 0
                        preroll.clear()

            await db.update_channel_last_seen(channel.id)

        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[{channel.id}] Unexpected error: {e}", exc_info=True)
        finally:
            if proc and proc.returncode is None:
                proc.kill()
                await proc.communicate()

        logger.info(f"[{channel.id}] Reconnecting in {backoff}s…")
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 120)


async def start_capturer(ws_manager) -> None:
    """Launch a VOX capture task per enabled channel."""
    config  = get_config()
    enabled = [ch for ch in config.channels if ch.enabled]

    if not enabled:
        logger.warning("No enabled channels in config — capturer idle")
        return

    logger.info(f"Starting VOX capturer for {len(enabled)} channel(s)")

    tasks = [
        asyncio.create_task(
            capture_channel(ch, ws_manager),
            name=f"capture_{ch.id}",
        )
        for ch in enabled
    ]

    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        logger.info("All capture tasks stopped")
