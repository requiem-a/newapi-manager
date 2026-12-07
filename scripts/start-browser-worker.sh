#!/bin/bash
set -euo pipefail

if [[ ! ${BROWSER_VNC_PASSWORD:-} =~ ^[A-Za-z0-9]{8}$ ]]; then
    echo 'BROWSER_VNC_PASSWORD must be eight ASCII letters or digits' >&2
    exit 1
fi

pids=()
cleanup() {
    if (( ${#pids[@]} )); then
        kill "${pids[@]}" 2>/dev/null || true
        wait "${pids[@]}" 2>/dev/null || true
    fi
}
trap cleanup EXIT
trap 'exit 0' TERM INT

export XAUTHORITY="$XDG_RUNTIME_DIR/Xauthority"
umask 077
touch "$XAUTHORITY"
xauth add "$DISPLAY" . "$(tr -d '-' </proc/sys/kernel/random/uuid)"
Xvfb "$DISPLAY" -screen 0 1366x900x24 -nolisten tcp -auth "$XAUTHORITY" &
pids+=("$!")
for (( attempt = 0; attempt < 50; attempt++ )); do
    if xdpyinfo >/dev/null 2>&1; then break; fi
    sleep 0.1
done
xdpyinfo >/dev/null

openbox --sm-disable &
pids+=("$!")
x11vnc -storepasswd "$BROWSER_VNC_PASSWORD" "$XDG_RUNTIME_DIR/vnc.pass" >/dev/null
unset BROWSER_VNC_PASSWORD
x11vnc -display "$DISPLAY" -localhost -rfbauth "$XDG_RUNTIME_DIR/vnc.pass" -rfbport 5900 -forever -quiet &
pids+=("$!")
websockify --web /usr/share/novnc "${BROWSER_DESKTOP_ADDR:-127.0.0.1:6080}" 127.0.0.1:5900 &
pids+=("$!")
"${BROWSER_WORKER_BINARY:-/app/newapi-browser}" &
pids+=("$!")
wait -n "${pids[@]}"
