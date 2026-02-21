#!/usr/bin/env bash
# Broadcastify Transcriber — Installation Script
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

log()  { echo "[+] $1"; }
warn() { echo "[!] $1"; }
err()  { echo "[x] $1"; exit 1; }

if [ "$EUID" -eq 0 ]; then
    err "Do not run as root. Run as your normal user."
fi

# ── System dependencies ────────────────────────────────────────────────────────
log "Installing system dependencies (ffmpeg, python3-venv)..."
sudo apt-get update -q
sudo apt-get install -y ffmpeg python3 python3-pip python3-venv python3-dev

# ── Data directories ───────────────────────────────────────────────────────────
log "Creating data directories..."
mkdir -p "$HOME/broadcastify-transcriber/audio"

# ── Python virtual environment ─────────────────────────────────────────────────
VENV="$SCRIPT_DIR/venv"
if [ ! -d "$VENV" ]; then
    log "Creating Python virtual environment..."
    python3 -m venv "$VENV"
fi

log "Installing Python packages..."
"$VENV/bin/pip" install --upgrade pip -q
"$VENV/bin/pip" install -r "$SCRIPT_DIR/requirements.txt" -q

# ── Pre-download Whisper model ─────────────────────────────────────────────────
log "Pre-downloading Whisper base.en model (this may take a minute)..."
"$VENV/bin/python" -c "
from faster_whisper import WhisperModel
WhisperModel('base.en', device='cpu', compute_type='int8')
print('Model downloaded successfully.')
" || warn "Whisper model download failed — will retry on first run."

# ── Systemd service ────────────────────────────────────────────────────────────
SERVICE_NAME="broadcastify-transcriber"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

log "Installing systemd service..."
cat > /tmp/${SERVICE_NAME}.service << EOF
[Unit]
Description=Broadcastify Transcriber
After=network-online.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$SCRIPT_DIR
ExecStart=$VENV/bin/uvicorn backend.main:app --host 0.0.0.0 --port 8081
Restart=on-failure
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

sudo mv /tmp/${SERVICE_NAME}.service "$SERVICE_FILE"
sudo systemctl daemon-reload

# ── Done ───────────────────────────────────────────────────────────────────────
echo ""
log "Installation complete!"
echo ""
echo "Next steps:"
echo ""
echo "  1. Edit config.yaml and add your Broadcastify stream URLs:"
echo "     nano $SCRIPT_DIR/config.yaml"
echo ""
echo "  2. Enable and start the service:"
echo "     sudo systemctl enable --now $SERVICE_NAME"
echo ""
echo "  3. Open the web UI:"
echo "     http://$(hostname -I | awk '{print $1}'):8081"
echo ""
echo "  4. View live logs:"
echo "     journalctl -u $SERVICE_NAME -f"
echo ""
echo "  To run manually (for testing):"
echo "     cd $SCRIPT_DIR && source venv/bin/activate"
echo "     uvicorn backend.main:app --host 0.0.0.0 --port 8081 --reload"
