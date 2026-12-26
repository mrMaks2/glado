#!/bin/bash
# Keep the container's Chromium sandbox and the demo's DNS isolation independent
# of the options provided by the browser library.
set -eu
args=()
for arg in "$@"; do
    case "$arg" in
        --no-sandbox|--disable-setuid-sandbox) continue ;;
        *) args+=("$arg") ;;
    esac
done
if [[ -n "${WB_SIMULATOR_URL:-}" ]]; then
    if [[ "${GLADO_MANUAL_WB_STOREFRONT:-}" == 1 && "${DJANGO_SETTINGS_MODULE:-}" == wb_simulator.settings && "${WB_SIMULATOR_URL}" == http://wb-simulator:8099 ]]; then
        args+=("--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE *.wildberries.ru, EXCLUDE *.wb.ru, EXCLUDE *.wbbasket.ru, EXCLUDE *.wbstatic.net")
    else
        args+=("--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1, EXCLUDE wb-simulator")
    fi
fi
exec /usr/bin/chromium "${args[@]}"
