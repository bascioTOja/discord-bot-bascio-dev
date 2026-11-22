#!/usr/bin/env bash
# Wspólna konfiguracja dla skryptów deploy. Ładowany przez `source`.
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_NAME="${SERVICE_NAME:-bascio-dev-bot}"
BRANCH="${BRANCH:-main}"
REMOTE="${REMOTE:-origin}"
RUN_USER="${RUN_USER:-$(stat -c '%U' "$APP_DIR")}"
UNIT_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

export PATH="$HOME/.local/bin:$PATH"

log()  { printf '\033[92m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[93m[!]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[91m[x]\033[0m %s\n' "$*" >&2; exit 1; }

ensure_uv() {
    if ! command -v uv >/dev/null 2>&1; then
        log "Instaluję uv (~/.local/bin)..."
        curl -LsSf https://astral.sh/uv/install.sh | sh
        command -v uv >/dev/null 2>&1 || die "Nie udało się zainstalować uv"
    fi
}

sync_deps() {
    ensure_uv
    log "Synchronizuję zależności (uv sync)..."
    (cd "$APP_DIR" && uv sync --frozen --no-dev)
}

service_installed() {
    [[ -f "$UNIT_FILE" ]]
}

require_service() {
    service_installed || die "Usługa ${SERVICE_NAME} nie jest zainstalowana. Uruchom: deploy/install.sh"
}

# Czeka chwilę i sprawdza, czy usługa nadal działa (łapie crash zaraz po starcie).
check_running() {
    sleep "${1:-5}"
    if systemctl is-active --quiet "$SERVICE_NAME"; then
        log "Bot działa ✔"
        journalctl -u "$SERVICE_NAME" -n 15 --no-pager || true
    else
        warn "Bot NIE działa! Ostatnie logi:"
        journalctl -u "$SERVICE_NAME" -n 50 --no-pager || true
        exit 1
    fi
}
