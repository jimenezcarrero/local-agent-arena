#!/bin/bash
# Exercise real user-unit timeouts with a dummy workload and no power changes.
set -euo pipefail
unit="muse-timeout-test-$$.service"
result=$(systemd-run --user --unit="$unit" --collect --wait --pipe \
  --service-type=exec -p RuntimeMaxSec=28min -p TimeoutStopSec=45s \
  -p 'ExecStopPost=/usr/bin/sleep 5' \
  -p 'ExecStopPost=/usr/bin/echo post-stop-complete' \
  /usr/bin/systemctl --user show "$unit" -p RuntimeMaxUSec -p TimeoutStopUSec)
printf '%s\n' "$result"
grep -Fxq 'RuntimeMaxUSec=28min' <<<"$result"
grep -Fxq 'TimeoutStopUSec=45s' <<<"$result"
grep -Fxq 'post-stop-complete' <<<"$result"
