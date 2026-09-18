#!/usr/bin/env bash
# Run the dashboard web server in the foreground. Stop with Ctrl-C.
# Or use the long-running systemd unit (systemd/news-scan-web.service).
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
exec .venv/bin/python -m news_scan serve "$@"
