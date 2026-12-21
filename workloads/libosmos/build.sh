#!/bin/bash
# Rootless build shared by Actions and the serving account.
set -euo pipefail
cd "$(dirname "$0")"
image=localhost/ai-box-libosmos:0.34.3
if [[ ! -f osmos.tar.gz ]]; then
    curl --proto '=https' --proto-redir '=https' --fail --location --retry 3 \
        https://github.com/mrsirg97-rgb/libosmos/releases/download/v0.34.3/osmos-0.34.3.tar.gz \
        --output osmos.tar.gz
fi
podman build --network=none --http-proxy=false --format oci --platform linux/amd64 \
    --pull=missing --tag "$image" .
for binary in osmos-serve osmos-api; do
    podman run --rm --network=none --read-only --cap-drop=all --security-opt=no-new-privileges \
        --entrypoint="/bin/$binary" "$image" --version
done
podman image inspect --format '{{.Id}}' "$image"
