# Serving account configuration

For the packaged Qwen4, Qwen3.8 27B, Qwen3.8 Flash Next and Inkling profiles, follow the [Gufo workload](../workloads/gufo/README.md). Its installer supplies the foreground launcher and verified model assets, then merges the serving account's routes and catalog.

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
| `local-agent/qwen3.8-27b` | Same | llama-swap on 8080 |
| `local-agent/qwen3.8-flash-next` | Same | llama-swap on 8080 |
| `local-agent/inkling-2-mini` | Same | llama-swap on 8080 |
| `local-chat/qwen4-35b-a3b`, `local-chat/qwen3.8-27b`, `local-chat/qwen3.8-flash-next`, `local-chat/inkling-2-mini` | Chat Completions, including streaming | Same catalog and processes on 8080 |
| `local-stt/cohere-transcribe-2-nano` | Transcription | Authenticated speech API on 9070, independent of llama-swap |

Bifrost removes the provider prefix before dispatch. Switching from `local-chat/qwen4-35b-a3b` to `local-agent/qwen4-35b-a3b` keeps the same model. Switching to Inkling requests a different engine process. The second provider illustrates an optional reduced set of native operations. Bifrost can translate a Responses request to Chat Completions. Remove `local-chat` if every client uses `local-agent`.

The IDs match the packaged [Gufo profiles](../workloads/gufo/profiles/). The Qwen3.8 27B profile selects the Unsloth UD-Q8_K_XL file. Flash Next uses the four Unsloth UD-Q4_K_XL shards. MiniMax H3 needs a video job API outside the supported routes. The examples leave it out.

## Configure switching

1. Prepare the [serving account and model storage](../README.md#switch-models-on-demand). Run `ai-box-llama-swap init` as that account. This creates the private directory and backend key without activating a catalog.
2. Edit a private copy of the catalog. The packaged `./.local/bin/serve-gufo` serves the installed profiles. Remove any uninstalled IDs from both the route and catalog. It receives the catalog ID and assigned port, and reads verified weights under `AI_BOX_MODELS_DIR` (`/var/models`). `ttl` is an example idle timeout in seconds. Substitute your engine command and readiness path. Each model needs the same ID on both sides or an explicit `useModelName` for the engine.
3. For `"network": "router"`, join `--network=container:ai-box-llama-swap` and bind the assigned port inside that namespace on 127.0.0.1. Publish no engine ports. Only trusted engines belong here. For a legacy launcher listening on host loopback, omit the field or select `"host"` and require backend authentication. The launcher must handle shutdown and release the GPU. Keep credentials out of commands.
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


## Connect Pi

On the client, copy [models.json](pi/models.json) to `~/.pi/agent/models.json`. Merge its two provider entries if that file already exists. Replace `ai-box.local` with the appliance LAN address and `ai-box` with its Tailscale address or MagicDNS name. The URL ends in `:8081/v1` in both cases. The provider names deliberately select the connection. Pi does not fail over between them.

Set `AI_BOX_BIFROST_KEY` from a private copy of the general Bifrost client key. Use the serving account's `~/.config/ai-box/bifrost/client-key`. Keep backend and admin credentials on the appliance. With a private client-side file at the path below, run

```sh
export AI_BOX_BIFROST_KEY="$(cat ~/.config/ai-box/bifrost/client-key)"
pi --list-models ai-box
pi --provider ai-box-tail --model local-agent/qwen4-35b-a3b
pi --provider ai-box-tail --model local-agent/qwen3.8-27b
pi --provider ai-box-lan --model local-agent/inkling-2-mini
```

The [Pi model configuration](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/models.md) targets OpenAI Chat Completions. Both providers offer all four models, image input and a 16,384-token client output limit. Flash Next has a 262,144-token context. The other profiles have 65,536 tokens each. Direct LAN HTTP carries the bearer token and prompts in cleartext. Prefer Tailscale for private transport.

## Add a remote inference machine

The [coding example](routes/remote-coding.json) includes all four local models and a sample `cuda-coding` provider. Merge only the `remotes` object into an existing `~/.config/ai-box/bifrost-backend.json` to preserve the current local and speech routes. A remote-only gateway can omit `port` and `providers`. Remote models never enter the local llama-swap catalog.

1. Configure an authenticated OpenAI-compatible endpoint on the second machine, for example its own llama-swap. Limit access to the gateway over Tailscale. Use a distinct inference-only key scoped to its models.
2. Replace the example address, port and model IDs. Each remote uses HTTP at a literal RFC 1918 or Tailscale-range IPv4 address and port 1024–65535. Use a name such as `cuda-coding` with lowercase hyphen-separated segments. The `local` prefix is reserved. Select only operations that the backend supports.
3. As the serving account, put the matching private key in `~/.config/ai-box/bifrost/remote-cuda-coding-key` with mode 0600. The filename follows `remote-PROVIDER-key`. Each provider needs a distinct 32–256 character printable ASCII token without spaces. Keep the token out of JSON. Missing or invalid credentials prevent gateway startup.
4. Restart `ai-box-bifrost.service` with `systemctl --user restart ai-box-bifrost.service`. Select `cuda-coding/coding-model` through the same gateway client key. The speech-only key stays restricted to transcription. Add this model to Pi only after confirming its context size and supported features.

To exercise the real Bifrost binary against two synthetic endpoints without contacting a remote host, run `unshare --user --map-root-user --net python3 scripts/check_remote_bifrost.py` on a Linux host with the image's binary and user namespaces.
