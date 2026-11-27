#!/usr/bin/env bash
# ============================================================
# INHIBIT-OR-RUN
# ============================================================
# Usage: inhibit-or-run.sh <why> <command> [args...]
#
# Runs <command> under a sleep-blocking inhibitor so hypridle's
# idle suspend can't land mid-run. A timer catch-up run fired at
# boot, before login, has no active session, and polkit refuses
# the inhibitor; in that case run without it rather than fail.
set -euo pipefail
why="$1"; shift
if systemd-inhibit --what=sleep --mode=block --why="$why (probe)" true 2>/dev/null; then
    exec systemd-inhibit --what=sleep --mode=block --why="$why" "$@"
fi
echo "inhibit-or-run: sleep inhibitor refused (no active session?); running without it" >&2
exec "$@"
