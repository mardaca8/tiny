FROM python:3.12-slim-bookworm

# Virtual screen for the browser, and noVNC to look at it (and log in to Facebook) from another computer.
RUN apt-get update && apt-get install -y --no-install-recommends \
        xvfb x11vnc novnc websockify fonts-dejavu-core fonts-noto-color-emoji libatomic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN pip install --no-cache-dir -r requirements.txt && playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*
COPY *.py settings.yaml entrypoint.sh ./

# Everything that must survive a rebuild lives in /data: the browser profile (the Facebook login),
# the database, the street index and the map tile cache.
RUN useradd --create-home --system reidai && mkdir /data && chown reidai /data \
    && mkdir -p /tmp/.X11-unix && chmod 1777 /tmp/.X11-unix
USER reidai
VOLUME /data
ENV REIDAI_DB=/data/reidai.db REIDAI_PROFILE=/data/profile REIDAI_STREETS=/data/streets.json \
    REIDAI_TILES=/data/tiles DISPLAY=:99 PYTHONUNBUFFERED=1
EXPOSE 6080

CMD ["sh", "entrypoint.sh"]
