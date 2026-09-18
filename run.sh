#!/usr/bin/env bash
# Daily run entry. Invoked by the systemd timer, right after job-scan.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

# The timer can fire before the network is up (Persistent=true catch-up right
# after resume-from-suspend). Wait until GitHub resolves, up to ~5 min.
for _ in $(seq 1 60); do
  getent hosts api.github.com >/dev/null 2>&1 && break
  sleep 5
done

# Run AFTER job-scan, not beside it: both load the same Gemma, and running
# second means the model is already warm. The unit's After= orders the two
# start jobs when both timers fire; this loop is the belt-and-braces for the
# case where job-scan is mid-run for any other reason. Cap the wait at 2 h.
for _ in $(seq 1 240); do
  [[ "$(systemctl --user is-active job-scan.service 2>/dev/null)" == "activating" ]] || break
  sleep 30
done

exec .venv/bin/python -m news_scan run "$@"
