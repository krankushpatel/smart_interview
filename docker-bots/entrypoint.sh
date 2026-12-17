#!/usr/bin/env bash
set -euo pipefail

export DISPLAY="${DISPLAY:-:99}"
Xvfb "${DISPLAY}" -screen 0 1280x720x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &
XVFB_PID=$!

# Start headless PulseAudio with a virtual null sink so WebAudio / WebRTC audio graphs initialize cleanly without hardware soundcards
if command -v pulseaudio >/dev/null 2>&1; then
  pulseaudio --start --exit-idle-time=-1 >/tmp/pulse.log 2>&1 || true
  pactl load-module module-null-sink sink_name=bot_virtual_sink sink_properties=device.description=BotVirtualSink >/dev/null 2>&1 || true
  pactl set-default-sink bot_virtual_sink >/dev/null 2>&1 || true
fi

cleanup() {
  if [ -n "${XVFB_PID:-}" ]; then
    kill "${XVFB_PID}" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

exec python3 /app/docker-bots/container_runner.py "$@"
