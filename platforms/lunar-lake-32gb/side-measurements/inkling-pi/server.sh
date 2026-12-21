#!/bin/bash
# Only the host publication is loopback-only. The server also listens on
# the shared internal omarchy-agent-local network for other containers.
set -euo pipefail
image=ghcr.io/omacom/omarchy-local-ai/llamacpp-inkling2@sha256:30fa9a62980e2125993624e4e93fbb01b354b3c2062a2e52c97cc715c360a38f
models=$HOME/.local/share/omarchy/agent-local/models/inkling-2-mini-llamacpp/8ad752d62c5fdc23
if [[ ${1:-} == --version ]]; then
    exec podman run --pull=never --rm --network none "$image" llama-server --version
fi
args=()
while (($#)); do
    if [[ $1 == --host ]]; then
        [[ $2 == 127.0.0.1 ]] || exit 64
        shift 2
    else
        args+=("$1")
        shift
    fi
done
exec podman run --pull=never --rm --name "${INKLING_CONTAINER:-inkling-night-local}" --group-add keep-groups \
    --network omarchy-agent-local --publish 127.0.0.1:8080:8080 \
    --security-opt=no-new-privileges --device /dev/dri/renderD128 --cap-drop all \
    --read-only --volume "$models:/models:ro" "$image" llama-server --host 0.0.0.0 "${args[@]}"
