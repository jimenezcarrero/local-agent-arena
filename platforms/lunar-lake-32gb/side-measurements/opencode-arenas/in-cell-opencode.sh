#!/bin/bash
# OpenCode in the same cell as Pi in ../muse15-marathon/in-cell-pinned.sh. The server and the suite run
# outside. Each run has its own home, so OpenCode finds no other sessions, settings, plugins or logins.
set -euo pipefail
root=${BRIDGE_ROOT:?}
venv=$(realpath "$root/.venv")
[[ $PWD == "$root"/*/work ]] || exit 65
home=${PWD%/*}/home
[[ -d $home ]] || exit 66
mkdir -p ../scratch
exec /usr/bin/bwrap --unshare-user --unshare-pid --die-with-parent --new-session --clearenv \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 \
  --ro-bind /etc/ld.so.cache /etc/ld.so.cache --ro-bind /etc/localtime /etc/localtime \
  --ro-bind /etc/hosts /etc/hosts --ro-bind /etc/nsswitch.conf /etc/nsswitch.conf \
  --ro-bind /etc/passwd /etc/passwd --ro-bind /etc/group /etc/group \
  --proc /proc --dev /dev --bind "$PWD/../scratch" /tmp \
  --ro-bind "$venv" "$venv" --symlink "$venv" /opt/venv \
  --bind "$home" /home/bench --ro-bind "$(realpath "$root/opencode.json")" /opt/opencode.json \
  --setenv HOME /home/bench --setenv SHELL /bin/bash --setenv LANG C.UTF-8 \
  --setenv PATH /opt/venv/bin:/usr/bin --setenv OPENCODE_CONFIG /opt/opencode.json \
  --setenv OPENCODE_DISABLE_AUTOUPDATE 1 --setenv OPENCODE_DISABLE_MODELS_FETCH 1 \
  --setenv PYTEST_DISABLE_PLUGIN_AUTOLOAD 1 \
  --bind "$PWD" /work --chdir /work -- /usr/lib/opencode/opencode "$@"
