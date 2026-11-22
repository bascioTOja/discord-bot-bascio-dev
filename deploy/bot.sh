#!/usr/bin/env bash
# Sterowanie botem: deploy/bot.sh {start|stop|restart|status|logs}
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

main() {
    require_service
    case "${1:-}" in
        start)
            sudo systemctl start "$SERVICE_NAME"
            check_running 3
            ;;
        stop)
            sudo systemctl stop "$SERVICE_NAME"
            log "Bot zatrzymany"
            ;;
        restart)
            sudo systemctl restart "$SERVICE_NAME"
            check_running
            ;;
        status)
            systemctl status "$SERVICE_NAME" --no-pager || true
            ;;
        logs)
            shift
            journalctl -u "$SERVICE_NAME" -f -n "${1:-100}"
            ;;
        *)
            echo "Użycie: $0 {start|stop|restart|status|logs [N]}" >&2
            exit 2
            ;;
    esac
}

main "$@"
