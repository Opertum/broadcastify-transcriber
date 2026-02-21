# Broadcastify Transcriber

A real-time transcription system for [Broadcastify](https://www.broadcastify.com) internet radio scanner feeds (police, fire, EMS). Captures live audio using VOX (voice-activated) detection, transcribes each transmission with OpenAI Whisper, stores results in SQLite, and serves a searchable web UI.

## About Broadcastify

[Broadcastify](https://www.broadcastify.com) is the world's largest platform for live public safety radio streaming. Volunteer feed providers connect scanner receivers to the internet and stream them through Broadcastify, covering tens of thousands of agencies across the US and internationally — police, fire, EMS, aviation, railroad, amateur radio, and more.

### Finding feeds

- Browse by state/county/agency at **broadcastify.com/listen**
- Each feed has a numeric ID in its URL: `broadcastify.com/webPlayer/7254` → feed ID `7254`
- Feeds are organized by county and may cover conventional analog radio, P25 digital, DMR, or mixed systems

### Feed types

| Type | Description |
|------|-------------|
| Conventional analog | Simple FM voice channels; most common on older systems |
| P25 Phase 1/2 | Digital public safety standard; sounds the same as analog once decoded |
| DMR / MotoTRBO | Digital Mobile Radio; used by some agencies and utilities |
| Trunked systems | Radio channels shared dynamically across many agencies/talkgroups |

All of these are presented as a standard audio stream by Broadcastify — the transcriber doesn't need to know the underlying radio technology.

### Free vs. Premium

| Feature | Free | Premium (~$30/yr) |
|---------|------|-------------------|
| Listening | Unlimited | Unlimited |
| Audio ads | Yes — injected periodically into the stream | No |
| Stream URL format | `cdnstream1.com/{FEED_ID}` | `listen.broadcastify.com/...?xan=TOKEN` |
| Stream quality | Standard | Higher bitrate available |
| Concurrent streams | Limited | Higher limits |

**Free tier note:** Audio ads injected by Broadcastify will be captured and transcribed as if they were transmissions. Upgrade to Premium to eliminate this.

### Getting your stream URL

**Free tier:**
```
https://broadcastify.cdnstream1.com/{FEED_ID}
```
Replace `{FEED_ID}` with the numeric feed ID (e.g. `7254`).

**Premium tier** — Token-based URLs that look like:
```
https://listen.broadcastify.com/XXXX.mp3?nc=NNNNN&xan=XXXXXXXX
```
To find yours:
1. Open the Broadcastify web player for your feed in Chrome/Firefox.
2. Open DevTools → **Network** tab → filter by **Media**.
3. Play the stream; the `.mp3` URL with `xan=` token appears in the network requests.
4. Copy the full URL (including query parameters) into `config.yaml`.

> **Token expiry:** Premium tokens are session-scoped and expire when your browser session ends. If the capturer starts logging reconnect errors, grab a fresh URL from DevTools.

### Legal note

Listening to and transcribing public safety radio is legal in most US jurisdictions — these are unencrypted transmissions on public airwaves, and Broadcastify streams them publicly. Laws vary by state; a few states restrict the use of scanner recordings in connection with crimes. This tool is intended for monitoring, research, and archival purposes.

---

## Features

- **VOX capture** — opens a recording only when speech is detected; closes automatically on silence. No fixed-length chunking, no wasted audio.
- **Auto-calibration** — measures the stream's actual noise floor on each connect and sets the VOX threshold dynamically.
- **Pre-roll buffer** — captures 500 ms of audio before the VOX trigger fires, so the first syllable is never clipped.
- **Tone/noise filtering** — alert tones, paging tones, MDC1200 bursts, and station ID tones are automatically detected and labeled `[tone/noise]` rather than producing garbage transcription text.
- **Real-time web UI** — live feed of incoming transmissions via WebSocket; play audio alongside the transcription.
- **Search & filter** — full-text search, per-channel filter, and date-range filter over all stored transmissions.
- **Multiple channels** — each channel runs as an independent asyncio task with its own reconnect loop.
- **Whisper transcription** — uses `faster-whisper` with VAD filtering. Falls back to `openai-whisper` if AVX is unavailable.
- **Configurable retention** — set `keep_audio: false` to delete WAV files after transcription.

---

## Requirements

### System
- Python 3.10+
- `ffmpeg` (for stream capture and PCM conversion)

### Python packages
See `requirements.txt`. Key dependencies:
- `fastapi`, `uvicorn` — web server
- `sqlalchemy[asyncio]`, `aiosqlite` — async SQLite ORM
- `faster-whisper` — Whisper inference
- `pyyaml`, `aiofiles`, `python-dateutil`

---

## Installation

```bash
# 1. Install system dependencies
sudo apt-get install ffmpeg python3-venv python3-dev

# 2. Clone / place the project
cd ~/broadcastify-transcriber

# 3. Create and activate a virtual environment
python3 -m venv venv
source venv/bin/activate

# 4. Install Python dependencies
pip install -r requirements.txt

# 5. Pre-download the Whisper model (optional — happens automatically on first run)
python -c "from faster_whisper import WhisperModel; WhisperModel('small.en', device='cpu')"
```

---

## Configuration

Edit `config.yaml` before starting.

```yaml
# ── Channels ──────────────────────────────────────────────────────────────────
channels:
  - id: "7254"
    name: "Chautauqua County Sheriff and Fire - North / Fredonia Area"
    stream_url: "https://listen.broadcastify.com/..."  # see "Getting your stream URL" above
    enabled: true   # set false to skip a channel without removing it

# ── Storage ───────────────────────────────────────────────────────────────────
database_path: "~/broadcastify-transcriber/data.db"
audio_dir:     "~/broadcastify-transcriber/audio/"

# ── Whisper ───────────────────────────────────────────────────────────────────
whisper_model:         "small.en"   # tiny.en / base.en / small.en / medium.en
transcription_device:  "cpu"        # "cpu" or "cuda"
transcription_threads: 4            # 0 = auto-detect

# ── VOX (voice-activated) capture ─────────────────────────────────────────────
vox_threshold:   300     # RMS amplitude (0–32767) — auto-calibrated at runtime
vox_preroll_ms:  500     # ms of audio captured before the VOX trigger fires

# ── Silence / duration gates ──────────────────────────────────────────────────
silence_duration:          1.5   # seconds of quiet to close a transmission
min_speech_duration:       2.0   # discard transmissions shorter than this
max_transmission_duration: 30.0  # hard cap per transmission

# ── Audio retention ───────────────────────────────────────────────────────────
keep_audio: true   # set false to delete WAV files after transcription

# ── Web server ────────────────────────────────────────────────────────────────
web_host: "0.0.0.0"
web_port: 8081
```

---

## Running

```bash
# From the project root, with the venv active:
uvicorn backend.main:app --host 0.0.0.0 --port 8081

# Or with auto-reload during development:
uvicorn backend.main:app --host 0.0.0.0 --port 8081 --reload
```

Open the web UI at **http://localhost:8081**.

### Systemd service (run on boot)

```ini
# /etc/systemd/system/broadcastify-transcriber.service
[Unit]
Description=Broadcastify Transcriber
After=network.target

[Service]
User=YOUR_USERNAME
WorkingDirectory=/home/YOUR_USERNAME/broadcastify-transcriber
ExecStart=/home/YOUR_USERNAME/broadcastify-transcriber/venv/bin/uvicorn \
    backend.main:app --host 0.0.0.0 --port 8081
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now broadcastify-transcriber
sudo journalctl -u broadcastify-transcriber -f   # follow logs
```

---

## Web UI

| Area | Description |
|------|-------------|
| **Sidebar** | Lists all channels with per-channel transmission counts. Click to filter the feed. |
| **Stats bar** | Running totals: total transmissions, today's count, pending transcriptions, channel count. |
| **Search** | Full-text search across all transcription text. |
| **Date range** | Filter transmissions to a specific date window. |
| **Transmission card** | Shows channel name, timestamp, duration, transcription text, and an in-page audio player. |
| **Live updates** | New transmissions appear in real-time via WebSocket without refreshing. Transcription text updates in-place as Whisper finishes. |

---

## Architecture

```
ffmpeg (per channel)
  └─ raw PCM 16kHz mono 16-bit → stdout
        │
        ▼
  capturer.py  ─── RMS per 100ms chunk
  ├── _calibrate()      — 5s noise floor sample → sets VOX threshold
  ├── pre-roll deque    — 500ms audio before trigger
  ├── VOX state machine — in_speech / silence_count / speech_count
  └── _save_and_queue() — write WAV → DB insert → WS broadcast → transcription queue
        │
        ▼
  transcriber.py  (asyncio queue worker)
  ├── faster-whisper with VAD filter
  ├── tone/noise detection — labels non-speech outputs [tone/noise]
  └── update DB → WS broadcast
        │
        ▼
  database.py  (SQLite via SQLAlchemy async)
  ├── channels table
  └── transmissions table
        │
        ▼
  main.py  (FastAPI)
  ├── REST API  /api/channels, /api/transmissions, /api/stats
  ├── Audio     /audio/{filename}
  ├── WebSocket /ws
  └── Frontend  /  +  /static/*
```

### VOX capture detail

Each channel runs a long-lived `ffmpeg` process piping raw signed 16-bit PCM at 16 kHz to the capturer. Every 100 ms the capturer:

1. Reads exactly 3200 bytes (1600 samples).
2. Calculates RMS amplitude.
3. Compares to the calibrated threshold.

**On speech start:** drains the pre-roll deque (500 ms of prior audio) into the recording buffer.
**During speech:** accumulates chunks; resets silence counter on each speech chunk.
**On silence:** increments silence counter; closes the recording after `silence_duration` seconds of quiet or `max_transmission_duration` seconds total.
**On close:** discards if shorter than `min_speech_duration`; otherwise writes a WAV file and queues for transcription.

### Auto-calibration

On each (re)connect, the capturer samples 5 seconds of the stream, calculates the 90th-percentile RMS of those chunks, and sets the working threshold to `p90 × 3`. This adapts to each stream's noise floor without manual tuning. The `vox_threshold` in `config.yaml` acts as a floor — the calibrated value is always at least that high.

### Alert tones and station ID handling

Public safety radio commonly transmits non-speech audio that still triggers the VOX:

- **Quickcall II / two-tone paging** — sequential tones used to alert fire/EMS units before a dispatch
- **MDC1200** — a short burst of digital data (sounds like a brief data warble) sent before or after voice
- **DTMF** — touch-tone sequences used for remote control or paging
- **Station ID tones** — FCC-required periodic identification, sometimes in Morse code or a tone burst
- **Alert/attention tones** — a single sustained tone preceding emergency dispatches

These pass the VOX threshold because they are loud, and they often exceed `min_speech_duration`. When Whisper processes them, it produces output like `[MUSIC]`, `[Tone]`, `♪`, or nonsense characters rather than real text.

The transcriber detects these patterns and stores `[tone/noise]` instead, keeping the database clean. The WAV file is still retained (if `keep_audio: true`) so you can play it back and verify.

---

## VOX Tuning Guide

| Symptom | Cause | Fix |
|---------|-------|-----|
| Many `[tone/noise]` entries | Alert tones triggering VOX | Normal behavior — they are correctly identified and labeled |
| Many `[no speech detected]` entries | VAD filter rejecting marginal audio | Lower `vox_threshold` so only clearer audio reaches Whisper |
| Missing quiet transmissions | Threshold too high | Lower `vox_threshold` (calibration won't go below this) |
| First word clipped | Pre-roll too short | Increase `vox_preroll_ms` (default 500 ms) |
| Transmissions run together | Silence gap too short | Increase `silence_duration` (default 1.5 s) |
| Recordings cut off mid-sentence | `max_transmission_duration` too short | Increase it (default 30 s) |
| Broadcastify ads captured | Free tier audio injection | Upgrade to a Premium account |

---

## Whisper Model Selection

| Model | Size | Speed (CPU) | Accuracy |
|-------|------|-------------|----------|
| `tiny.en` | ~40 MB | Very fast | Basic |
| `base.en` | ~150 MB | Fast | Good |
| `small.en` | ~500 MB | Moderate | Better |
| `medium.en` | ~1.5 GB | Slow | Best |

For scanner audio, `small.en` offers a good accuracy/speed tradeoff on a modern CPU. If you have a GPU, set `transcription_device: cuda` and use `medium.en` for best results.

---

## REST API

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/channels` | List all channels with transmission counts |
| `GET` | `/api/transmissions` | Paginated list; supports `page`, `limit`, `channel_id`, `search`, `date_from`, `date_to` |
| `GET` | `/api/transmissions/{id}` | Single transmission |
| `GET` | `/api/stats` | Aggregate stats |
| `GET` | `/audio/{filename}` | Serve WAV/MP3 audio file |
| `WS` | `/ws` | Real-time updates |

### WebSocket events

```jsonc
// On connect
{ "type": "connected", "data": { "total": 0, "today": 0, "pending": 0, "channels": 1 } }

// New transmission captured (before transcription)
{ "type": "transmission_new", "data": { "id": 42, "channel_id": "7254", "transcription_status": "pending", ... } }

// Transcription complete
{ "type": "transmission_updated", "data": { "id": 42, "transcription": "...", "transcription_status": "done", ... } }
```

---

## Troubleshooting

**Server won't start — port in use**
```bash
fuser -k 8081/tcp
```

**No transmissions appearing**
- Check logs: `journalctl -u broadcastify-transcriber -f` or console output.
- Look for `[CHANNEL_ID] Noise floor p90=NNN RMS → threshold=NNN` — confirms calibration ran.
- Look for `[CHANNEL_ID] ▶ TX open` — confirms VOX is triggering.
- If you see frequent reconnect messages, the stream URL may have expired (premium) or be unavailable.

**Transcription always says "[no speech detected]"**
- The VAD filter is rejecting the audio. Try setting `vox_threshold` lower so only clear speech reaches Whisper.
- Check that the WAV files in `audio_dir` actually contain speech when played back.

**`ModuleNotFoundError: No module named 'requests'`**
```bash
venv/bin/pip install requests
```
Missing transitive dependency in some faster-whisper versions.

**`VadOptions` keyword argument error**
Ensure you are using `speech_pad_ms` (not `threshold`) in `vad_parameters` — the latter is not a valid option in faster-whisper 1.x.

---

## License

MIT
