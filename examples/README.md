# Serving account configuration

The [ai-box directory](ai-box/) mirrors `~/.config/ai-box/` for the unprivileged serving account. On uCore, `~` may resolve to `/var/home/<account>`. Choose one route for `bifrost-backend.json`.

| Setup | Route file | Additional files |
| --- | --- | --- |
| Shared language models and always-on speech | [Combined](ai-box/bifrost-backend.json) | [Catalog](ai-box/llama-swap/config.json) and [speech workload](../workloads/cohere-npu/README.md) |
| Shared language models | [Swap only](routes/swap-only.json) | [Catalog](ai-box/llama-swap/config.json) |
| Cohere Nano alone | [Speech only](routes/speech-only.json) | The speech installer creates this route on a fresh account |
| Existing authenticated engine | [Single backend](routes/single-backend.json) | Backend key in `~/.config/ai-box/api-key` and engine listening on `127.0.0.1:8080` |

## How the combined route works

| Client model | Native operations | Destination |
| --- | --- | --- |
| `local-agent/qwen4-35b-a3b` | Chat Completions and Responses, including streaming | llama-swap on 8080 |
| `local-agent/qwen3.8-flash-next` | Same | llama-swap on 8080 |
| `local-agent/inkling-2-mini` | Same | llama-swap on 8080 |
| `local-chat/qwen4-35b-a3b`, `local-chat/inkling-2-mini` | Chat Completions, including streaming | Same catalog and processes on 8080 |
| `local-stt/cohere-transcribe-2-nano` | Transcription | Authenticated speech API on 9070, independent of llama-swap |

Bifrost removes the provider prefix before dispatch. Switching from `local-chat/qwen4-35b-a3b` to `local-agent/qwen4-35b-a3b` keeps the same model. Switching to Inkling requests a different engine process. The second provider illustrates an optional reduced set of native operations. Bifrost can translate a Responses request to Chat Completions. Remove `local-chat` if every client uses `local-agent`.

These are proposed IDs for the Unsloth Qwen4 35B-A3B and Qwen3.8 Flash-Next variants and Thinking Machines Inkling 2 Mini. Model selection and quantization belong in your launcher. MiniMax H3 needs a video job API outside the supported routes. The examples leave it out.

## Configure switching

1. Prepare the [serving account and model storage](../README.md#switch-models-on-demand). Run `ai-box-llama-swap init` as that account. This creates the private directory and backend key without activating a catalog.
2. Edit a private copy of the catalog. **`./.local/bin/serve-gufo` is a placeholder** for an operator-provided foreground launcher relative to the serving user's home. It receives the catalog ID and assigned port, and reads verified weights under `AI_BOX_MODELS_DIR` (`/var/models`). `ttl` is an example idle timeout in seconds. Substitute your engine command and readiness path. Each model needs the same ID on both sides or an explicit `useModelName` for the engine.
3. Publish only an authenticated endpoint on the assigned loopback port. [Gufo](https://gufo.blog/docs/0.42.0/server) ignores keys, so keep its listener inside an isolated network behind an authenticated adapter. The launcher must handle shutdown and release the GPU. Keep credentials out of commands.
4. Back up existing private files first. From the repository root on a **fresh** account, the following installs the language route. Replace `$catalog` with the path to your edited copy.

```sh
set -eu
umask 077
root="$HOME/.config/ai-box"
catalog="$HOME/private-config/llama-swap/config.json"
test -f "$catalog"
test ! -e "$root/bifrost-backend.json"
test ! -e "$root/llama-swap/config.json"
install -m 0600 examples/routes/swap-only.json "$root/bifrost-backend.json"
install -m 0600 "$catalog" "$root/llama-swap/config.json"
ai-box-llama-swap check
systemctl --user daemon-reload
systemctl --user start ai-box-llama-swap.service
systemctl --user restart ai-box-bifrost.service
```

For the combined configuration, follow the [speech installation steps](../workloads/cohere-npu/README.md). The installer adds `"speech": true` to this route. If speech already runs, use the combined route and preserve your other custom settings.

## Inspect the generated configuration

The combined example produces these native files. The previews are for inspection only. Edit the two operator inputs above to change behavior.

- [Bifrost config.json](generated/bifrost-config.json) shows the provider URLs, operations, virtual key grants and credential references. Bifrost writes it under `~/.config/ai-box/bifrost/`.
- [llama-swap config.yaml](generated/llama-swap-config.yaml) shows the loopback proxies and per-model pipe commands. The helper writes JSON-compatible YAML to `$XDG_RUNTIME_DIR/ai-box-llama-swap/router/` on each start. It generates `auth.yaml` separately from the private backend key.

Keep deployed files and credentials outside this checkout. The previews omit the private authentication file.

## Try the endpoints

Set `BIFROST_URL` to your gateway base URL ending in `/v1` and `BIFROST_KEY_FILE` to a private copy of the general client key. Prefer Tailscale. Direct LAN HTTP sends credentials and content in cleartext.

```sh
bifrost_request() {
    printf 'Authorization: Bearer %s\n' "$(cat "$BIFROST_KEY_FILE")" |
        curl --fail-with-body --silent --show-error -H @- "$@"
}
bifrost_request "$BIFROST_URL/models"
bifrost_request --json @examples/requests/chat.json "$BIFROST_URL/chat/completions"
bifrost_request --json @examples/requests/responses.json "$BIFROST_URL/responses"
```

The [chat request](requests/chat.json) selects Inkling and the [Responses request](requests/responses.json) selects Qwen4. See the [recording upload and Home Assistant instructions](../workloads/cohere-npu/README.md#transcribe-a-recording) for the speech-only client key.
