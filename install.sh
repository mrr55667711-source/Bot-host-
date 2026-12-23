#!/bin/sh
# একবার চালান:  sudo sh install.sh   (VPS রিবুট হলেও হোস্ট বট নিজে চালু হবে)
set -e
DIR=$(cd "$(dirname "$0")" && pwd)
PY=$(command -v python3)
cat > /etc/systemd/system/bot-hosting.service <<UNIT
[Unit]
Description=Telegram Bot Hosting
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
WorkingDirectory=$DIR
ExecStart=$PY $DIR/bot.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable bot-hosting
systemctl restart bot-hosting
sleep 3
systemctl status bot-hosting --no-pager
