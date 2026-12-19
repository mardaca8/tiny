FROM python:3.12-slim-bookworm

# Virtual screen for the browser, and noVNC to look at it (log in to Facebook, pass a "are you human" check).
RUN apt-get update && apt-get install -y --no-install-recommends \
        xvfb x11vnc novnc websockify fonts-dejavu-core fonts-noto-color-emoji libatomic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN pip install --no-cache-dir -r requirements.txt && playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*
COPY *.py settings.yaml entrypoint.sh ./

# The browser profile (the Facebook login and the sites' cookies) lives in /data and survives a rebuild.
RUN useradd --create-home --system shmotki && mkdir /data && chown shmotki /data \
    && mkdir -p /tmp/.X11-unix && chmod 1777 /tmp/.X11-unix
USER shmotki
VOLUME /data
ENV SHMOTKI_PROFILE=/data/profile DISPLAY=:98 PYTHONUNBUFFERED=1

CMD ["sh", "entrypoint.sh"]
