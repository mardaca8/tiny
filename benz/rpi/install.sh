#!/usr/bin/env bash
# Set up benz on a Raspberry Pi: Python venv, Telegram secrets, the 12:00 timer and the /topliak listener.
# Run from anywhere inside the cloned repo:  bash benz/rpi/install.sh   (safe to run again after git pull)
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd)"  # the benz/ folder
RUN_AS="$(id -un)"
ENV_FILE=/etc/benz.env
UNITS="benz-daily.service benz-daily.timer benz-listen.service"

echo "== Python environment in $DIR/.venv"
sudo apt-get install -y python3-venv >/dev/null
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install --quiet -r "$DIR/requirements.txt"

if [ ! -f "$ENV_FILE" ]; then
  echo "== Telegram secrets (same values as the GitHub secrets), saved to $ENV_FILE"
  read -rsp "TELEGRAM_BOT_TOKEN: " token; echo
  read -rp "TELEGRAM_CHAT_ID: " chat
  printf 'TELEGRAM_BOT_TOKEN=%s\nTELEGRAM_CHAT_ID=%s\n' "$token" "$chat" | sudo tee "$ENV_FILE" >/dev/null
  sudo chmod 600 "$ENV_FILE"
fi

echo "== Checking the message builds (nothing is sent)"
(cd "$DIR" && .venv/bin/python benz.py --dry-run >/dev/null)

echo "== systemd units"
for unit in $UNITS; do
  sed -e "s|@DIR@|$DIR|g" -e "s|@USER@|$RUN_AS|g" "$DIR/rpi/$unit" | sudo tee "/etc/systemd/system/$unit" >/dev/null
done
sudo systemctl daemon-reload
sudo systemctl enable --now benz-daily.timer benz-listen.service
sudo systemctl restart benz-listen.service  # pick up new code on re-runs

echo
systemctl list-timers benz-daily.timer --no-pager
systemctl --no-pager --lines=3 status benz-listen.service || true
echo
echo "Done. Send /topliak to the bot to test. Logs: journalctl -u benz-listen -u benz-daily -f"
