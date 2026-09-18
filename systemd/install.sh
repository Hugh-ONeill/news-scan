#!/usr/bin/env bash
# Install the systemd user units. Idempotent.
set -euo pipefail
TARGET="$HOME/.config/systemd/user"
mkdir -p "$TARGET"
HERE="$(cd "$(dirname "$0")" && pwd)"
cp "$HERE/news-scan.service" "$TARGET/news-scan.service"
cp "$HERE/news-scan.timer"   "$TARGET/news-scan.timer"
cp "$HERE/news-scan-web.service" "$TARGET/news-scan-web.service"
cp "$HERE/news-scan-watch.service" "$TARGET/news-scan-watch.service"
cp "$HERE/news-scan-watch.timer"   "$TARGET/news-scan-watch.timer"
systemctl --user daemon-reload
systemctl --user enable --now news-scan.timer
systemctl --user enable --now news-scan-web.service
systemctl --user enable --now news-scan-watch.timer
echo "Installed. Next runs:"
systemctl --user list-timers job-scan.timer news-scan.timer news-scan-watch.timer --no-pager
