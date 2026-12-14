FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY benz.py settings.yaml seniunijos.json ./

# Price history lives in /data, a volume, so it survives rebuilds.
RUN useradd --system benz && mkdir /data && chown benz /data
USER benz
VOLUME /data
ENV BENZ_HISTORY_FILE=/data/price_history.json PYTHONUNBUFFERED=1

# Answers /topliak and sends the daily message at 12:00 Vilnius time.
CMD ["python", "benz.py", "--listen", "--daily", "12:00"]
