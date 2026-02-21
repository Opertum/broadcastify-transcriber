from __future__ import annotations
import asyncio
import logging
import re
from pathlib import Path

from .config import get_config
from . import database as db
from .models import TransmissionResponse

logger = logging.getLogger(__name__)

# Whisper outputs these when it hears tones, music, MDC1200 bursts, or static
# instead of speech.  We detect and label them rather than storing garbage text.
_BRACKET_ONLY  = re.compile(r'^(\s*\[[^\]]+\]\s*)+$')          # e.g. [MUSIC] [Tone]
_MUSIC_SYMBOLS = re.compile(r'^[\s♪♩♬♫.,!?\-\u2019\u2018]+$')  # pure music-note chars


def _is_tone_or_noise(text: str) -> bool:
    """Return True if Whisper output looks like tones/music rather than speech."""
    if not text:
        return True
    if _BRACKET_ONLY.match(text):
        return True
    if _MUSIC_SYMBOLS.match(text):
        return True
    # Strip bracket tags and music symbols — if nothing meaningful remains it's noise
    cleaned = re.sub(r'\[[^\]]+\]', '', text)
    cleaned = re.sub(r'[♪♩♬♫]', '', cleaned).strip().strip('.,!? ')
    return len(cleaned) < 3


# Shared queue: capturer puts transmission IDs, worker reads them
transcription_queue: asyncio.Queue[int] = asyncio.Queue()

_whisper_model = None


def _load_model():
    """Load Whisper model (blocking, call in executor).

    Tries faster-whisper first (requires AVX). If the CPU lacks AVX support,
    falls back to openai-whisper automatically.
    """
    global _whisper_model
    if _whisper_model is not None:
        return _whisper_model

    config = get_config()
    logger.info(f"Loading Whisper model: {config.whisper_model} on {config.transcription_device}")

    try:
        from faster_whisper import WhisperModel
        _whisper_model = WhisperModel(
            config.whisper_model,
            device=config.transcription_device,
            cpu_threads=config.transcription_threads if config.transcription_threads > 0 else 4,
            compute_type="int8",
        )
        _whisper_model._backend = "faster"
        logger.info("Loaded faster-whisper model")
    except Exception as e:
        logger.warning(f"faster-whisper failed ({e}), falling back to openai-whisper")
        import whisper
        _whisper_model = whisper.load_model(config.whisper_model)
        _whisper_model._backend = "openai"
        logger.info("Loaded openai-whisper model")

    return _whisper_model


def _transcribe_file(filepath: str) -> str:
    """Blocking transcription call. Runs in a thread executor."""
    model = _load_model()

    if getattr(model, "_backend", "faster") == "openai":
        import whisper
        result = model.transcribe(filepath, language="en", fp16=False)
        text = result["text"].strip()
    else:
        segments, info = model.transcribe(
            filepath,
            beam_size=5,
            language="en",
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 250, "speech_pad_ms": 400},
            initial_prompt=(
                "Chautauqua County Sheriff, fire, EMS, police dispatch. "
                "Units, 10-4, 10-8, 10-20, 10-97, 10-98, copy, dispatch, "
                "respond, structure fire, traffic stop, medical, ambulance, "
                "Engine, Ladder, Rescue, Adam, Baker, Charlie, Delta, "
                "Fredonia, Dunkirk, Jamestown, Westfield, Mayville, "
                "county, township, road, avenue, street, highway, route."
            ),
        )
        text = " ".join(segment.text.strip() for segment in segments).strip()
        logger.debug(f"Transcribed ({info.duration:.1f}s audio): {text[:80]}")

    if not text:
        return "[no speech detected]"
    if _is_tone_or_noise(text):
        logger.debug(f"Tone/noise detected, discarding: {text!r}")
        return "[tone/noise]"
    return text


async def transcription_worker(ws_manager) -> None:
    """
    Long-running background task. Reads transmission IDs from the queue,
    transcribes the audio, updates the DB, and broadcasts updates.
    """
    loop = asyncio.get_running_loop()

    # Pre-load model in background thread
    try:
        await loop.run_in_executor(None, _load_model)
    except Exception as e:
        logger.error(f"Failed to pre-load Whisper model: {e}")
        logger.warning("Transcription will attempt to load model on first call")

    logger.info("Transcription worker ready")

    while True:
        tx_id = await transcription_queue.get()

        try:
            tx = await db.get_transmission(tx_id)
            if not tx:
                logger.warning(f"Transmission {tx_id} not found in DB, skipping")
                transcription_queue.task_done()
                continue

            if tx.transcription_status == "done":
                logger.debug(f"Transmission {tx_id} already transcribed, skipping")
                transcription_queue.task_done()
                continue

            filepath = tx.filepath
            if not Path(filepath).exists():
                logger.warning(f"Audio file not found: {filepath}")
                await db.update_transcription(tx_id, "[file not found]", status="failed")
                transcription_queue.task_done()
                continue

            logger.info(f"Transcribing transmission {tx_id}: {tx.filename}")
            await db.update_transcription(tx_id, None, status="processing")

            # Broadcast processing status immediately
            processing_tx = await db.get_transmission(tx_id)
            if processing_tx:
                tx_data = TransmissionResponse.model_validate(processing_tx)
                await ws_manager.broadcast({
                    "type": "transmission_updated",
                    "data": tx_data.model_dump(mode="json"),
                })

            # Run blocking whisper call in thread pool
            try:
                text = await asyncio.wait_for(
                    loop.run_in_executor(None, _transcribe_file, filepath),
                    timeout=300,  # 5-minute timeout per file
                )
                updated_tx = await db.update_transcription(tx_id, text, status="done")
                logger.info(f"Transcribed transmission {tx_id}: {text[:60]}...")
            except asyncio.TimeoutError:
                logger.error(f"Transcription timed out for transmission {tx_id}")
                updated_tx = await db.update_transcription(
                    tx_id, "[transcription timed out]", status="failed"
                )
            except Exception as e:
                logger.error(f"Transcription error for transmission {tx_id}: {e}")
                updated_tx = await db.update_transcription(
                    tx_id, f"[transcription error: {e}]", status="failed"
                )

            # Delete audio if keep_audio is false and transcription succeeded
            config = get_config()
            if not config.keep_audio and updated_tx and updated_tx.transcription_status == "done":
                try:
                    Path(tx.filepath).unlink(missing_ok=True)
                except Exception:
                    pass

            # Broadcast final result to WebSocket clients
            if updated_tx:
                tx_data = TransmissionResponse.model_validate(updated_tx)
                await ws_manager.broadcast({
                    "type": "transmission_updated",
                    "data": tx_data.model_dump(mode="json"),
                })

        except Exception as e:
            logger.error(f"Unexpected error in transcription worker: {e}", exc_info=True)
        finally:
            transcription_queue.task_done()
