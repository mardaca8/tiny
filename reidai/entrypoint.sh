#!/bin/sh
# Virtual screen + noVNC (http://<host>:6080/vnc.html), then the app.
set -e

if [ -z "$VNC_PASSWORD" ]; then
    echo "Set VNC_PASSWORD in .env: it protects the browser window, which is logged in to Facebook." >&2
    exit 1
fi

rm -f /tmp/.X99-lock
# Chromium's "profile in use" lock, left behind by the previous container.
rm -f /data/profile/SingletonLock /data/profile/SingletonSocket /data/profile/SingletonCookie
Xvfb :99 -screen 0 1280x900x24 -nolisten tcp &
mkdir -p "$HOME/.vnc"
x11vnc -storepasswd "$VNC_PASSWORD" "$HOME/.vnc/passwd" >/dev/null
x11vnc -display :99 -rfbauth "$HOME/.vnc/passwd" -forever -shared -localhost -rfbport 5900 -quiet -bg -o /tmp/x11vnc.log
websockify --web /usr/share/novnc 6080 localhost:5900 >/tmp/websockify.log 2>&1 &

# Streets and places of the map area from OpenStreetMap, refreshed monthly (on a restart).
if [ ! -f /data/streets.json ] || [ -n "$(find /data/streets.json -mtime +30)" ]; then
    python build_streets.py /data/streets.json || echo "warning: could not build the street index" >&2
fi

exec python reidai.py
