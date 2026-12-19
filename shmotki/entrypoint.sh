#!/bin/sh
# Virtual screen + noVNC (http://<host>:$NOVNC_PORT/vnc.html), then the bot.
# Display :98 and VNC port 5901, because reidai on the same host network has :99 and 5900.
set -e

if [ -z "$VNC_PASSWORD" ]; then
    echo "Set VNC_PASSWORD in .env: it protects the browser window, which is logged in to Facebook." >&2
    exit 1
fi
NOVNC_PORT=${NOVNC_PORT:-6081}

rm -f /tmp/.X98-lock
# Chromium's "profile in use" lock, left behind by the previous container.
rm -f /data/profile/SingletonLock /data/profile/SingletonSocket /data/profile/SingletonCookie
Xvfb :98 -screen 0 1280x900x24 -nolisten tcp &
mkdir -p "$HOME/.vnc"
x11vnc -storepasswd "$VNC_PASSWORD" "$HOME/.vnc/passwd" >/dev/null
x11vnc -display :98 -rfbauth "$HOME/.vnc/passwd" -forever -shared -localhost -rfbport 5901 -quiet -bg -o /tmp/x11vnc.log
websockify --web /usr/share/novnc "$NOVNC_PORT" localhost:5901 >/tmp/websockify.log 2>&1 &

exec python shmotki.py
