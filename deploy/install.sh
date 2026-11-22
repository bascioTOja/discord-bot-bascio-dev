#!/usr/bin/env bash
# Jednorazowa instalacja: uv, zależności, usługa systemd (autostart po restarcie serwera).
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

main() {
    [[ -f "$APP_DIR/.env" ]] || die "Brak $APP_DIR/.env (skopiuj .env.example i uzupełnij)"

    sync_deps

    log "Zapisuję $UNIT_FILE..."
    sudo tee "$UNIT_FILE" >/dev/null <<EOF
[Unit]
Description=Bascio Dev Discord bot
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=${RUN_USER}
WorkingDirectory=${APP_DIR}
ExecStart=${APP_DIR}/.venv/bin/python main.py
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=10
KillSignal=SIGINT
TimeoutStopSec=20

[Install]
WantedBy=multi-user.target
EOF

    sudo systemctl daemon-reload
    sudo systemctl enable "$SERVICE_NAME"
    log "Uruchamiam bota..."
    sudo systemctl restart "$SERVICE_NAME"
    check_running
}

main "$@"
