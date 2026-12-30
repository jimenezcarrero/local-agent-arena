#!/bin/bash
# Called through private PATH entries named pi and python3. The server and
# the suite run outside the cell. Only Pi and workspace pytest see /work.
set -euo pipefail
root=${BRIDGE_ROOT:?}
venv=$(realpath "$root/.venv")
case "${0##*/}" in
  pi) program=/opt/pi/pi ;;
  python3)
    if [[ ${1:-} != -m || ${2:-} != pytest ]]; then
      exec "$root/.venv/bin/python3" "$@"
    fi
    program=/opt/venv/bin/python3 ;;
  *) exit 64 ;;
esac
case "${BRIDGE_PI:?}" in
  0.80.10) pi_dir=$root/pi ;;
  1.10.0)
    pi_dir=/usr/lib/pi-coding-agent
    # A private copy, for when the installed Pi has moved on.
    if [[ -d $root/pi-1.10.0 ]]; then pi_dir=$root/pi-1.10.0; fi ;;
  *) exit 64 ;;
esac
[[ $PWD == "$root"/*/work ]] || exit 65
opts=()
args=()
while (($#)); do
  if [[ $1 == --session-dir ]]; then
    [[ $2 == "${PWD%/*}/pisessions" ]] || exit 66
    mkdir -p "$2"
    opts+=(--bind "$2" /sessions)
    args+=(--session-dir /sessions)
    shift 2
  else
    args+=("$1")
    shift
  fi
done
mkdir -p ../scratch
# Keep the original absolute venv path available for console-script shebangs.
exec /usr/bin/bwrap --unshare-user --unshare-pid --die-with-parent --new-session --clearenv \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 \
  --ro-bind /etc/ld.so.cache /etc/ld.so.cache --ro-bind /etc/localtime /etc/localtime \
  --ro-bind /etc/hosts /etc/hosts --ro-bind /etc/nsswitch.conf /etc/nsswitch.conf \
  --ro-bind /etc/passwd /etc/passwd --ro-bind /etc/group /etc/group \
  --proc /proc --dev /dev --bind "$PWD/../scratch" /tmp \
  --ro-bind "$pi_dir" /opt/pi --ro-bind "$venv" "$venv" --symlink "$venv" /opt/venv \
  --dir /home/bench/.pi/agent \
  --ro-bind "$root/source/suite/models.json.example" /home/bench/.pi/agent/models.json \
  --setenv HOME /home/bench --setenv SHELL /bin/bash --setenv LANG C.UTF-8 \
  --setenv PATH /opt/venv/bin:/opt/pi:/usr/bin --setenv PI_OFFLINE 1 \
  --setenv PI_SKIP_VERSION_CHECK 1 --setenv PYTEST_DISABLE_PLUGIN_AUTOLOAD 1 \
  --bind "$PWD" /work --chdir /work "${opts[@]}" -- "$program" "${args[@]}"
