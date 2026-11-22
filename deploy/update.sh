#!/usr/bin/env bash
# Deploy: pobiera najnowszy kod z gita, aktualizuje zależności i restartuje bota.
#   deploy/update.sh          - restartuje tylko gdy są zmiany
#   deploy/update.sh --force  - restartuje zawsze
#
# Uwaga: lokalne zmiany w plikach śledzonych przez gita są nadpisywane
# (git reset --hard). Pliki ignorowane (.env, bot_data.db, .venv) zostają nietknięte.
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

# Całość w funkcji: bash parsuje ją w całości przed wykonaniem, więc
# nadpisanie tego pliku przez `git reset` w trakcie działania jest bezpieczne.
main() {
    local force=0
    [[ "${1:-}" == "--force" ]] && force=1

    cd "$APP_DIR"

    log "Pobieram zmiany z ${REMOTE}/${BRANCH}..."
    git fetch --prune "$REMOTE" "$BRANCH"

    local old new
    old="$(git rev-parse HEAD)"
    new="$(git rev-parse "${REMOTE}/${BRANCH}")"

    if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
        warn "Lokalne zmiany w śledzonych plikach zostaną nadpisane:"
        git status --short --untracked-files=no
    fi

    git checkout -q "$BRANCH"
    git reset -q --hard "${REMOTE}/${BRANCH}"

    if [[ "$old" == "$new" && $force -eq 0 ]] && service_installed && systemctl is-active --quiet "$SERVICE_NAME"; then
        log "Brak nowych commitów ($(git log -1 --format='%h %s')). Nic do zrobienia (użyj --force, aby wymusić restart)."
        exit 0
    fi

    if [[ "$old" != "$new" ]]; then
        log "Zmiany:"
        git log --oneline "${old}..${new}"
    fi

    if ! service_installed; then
        log "Usługa nie jest zainstalowana — uruchamiam install.sh"
        exec "$APP_DIR/deploy/install.sh"
    fi

    sync_deps

    log "Restartuję bota..."
    sudo systemctl restart "$SERVICE_NAME"
    check_running
}

main "$@"
exit
