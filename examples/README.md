# Serving account configuration

For a resident Home Assistant conversation agent, [install Bolt](../workloads/bolt/README.md). The installer adds `"assistant": true` to the existing Bifrost route. Use `local-assistant/nemotron-bolt-e4b` and the dedicated `bifrost/assistant-client-key`. Keep Bolt outside the llama-swap catalog.

For the packaged Qwen4, Qwen3.8 27B, Qwen3.8 Flash Next and Inkling profiles, follow the [Gufo workload](../workloads/gufo/README.md). Its installer supplies the foreground launcher and verified model assets, then merges the serving account's routes and catalog.

For [Muse Glimmer 1.5](../workloads/muse/README.md), use the [libosmos profile](../workloads/libosmos/README.md) for vision and shared workers. The initial llama.cpp Vulkan setup serves text only. For NemoChonk Nano, use the [Gufo installer](../workloads/gufo/README.md#nemochonk-coordinator). It adds one chat model and leaves existing Gufo entries intact. The base examples retain exclusive switching. The [shared worker catalog](shared-workers/) shows a configured pair with public aliases. To allow NemoChonk and either worker engine to run together, follow the [swarm setup](../workloads/swarm/README.md).

To expose the swarm routes, [install the swarm API](../workloads/swarm/README.md#serve-the-swarm-through-bifrost). It adds the top-level `"swarm": true` setting to your existing paired route. Keep the swarm model IDs out of the llama-swap catalog. The default alias `local-swarm/nemochonk-swarm` selects Muse when installed. Existing clients that require Qwen4 should switch to `local-swarm/nemochonk-qwen4-swarm`. Qwen4-only installations keep their existing default. With shared libosmos workers, [the all-Muse route](../workloads/swarm/README.md#all-muse-alternative) replaces the resident pair on demand.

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
| `local-chat/nemochonk-nano-95b-a7b-preview` | Text Chat Completions, including streaming | Gufo Q4 with MTP through llama-swap on 8080 |
| `local-chat/muse-glimmer-1.5-30b` | Text Chat Completions, including streaming | llama.cpp through llama-swap on 8080 |
| `local-stt/cohere-transcribe-2-nano` | Transcription | Authenticated speech API on 9070, independent of llama-swap |

Bifrost removes the provider prefix before dispatch. Switching from `local-chat/qwen4-35b-a3b` to `local-agent/qwen4-35b-a3b` keeps the same model. Switching to Inkling requests a different engine process. Bifrost can translate a Responses request to Chat Completions. Use `local-chat` for NemoChonk and Muse Glimmer.

The Qwen and Inkling IDs match the packaged [Gufo profiles](../workloads/gufo/profiles/). The Qwen3.8 27B profile selects the Unsloth UD-Q8_K_XL file. Flash Next uses the four Unsloth UD-Q4_K_XL shards. MiniMax H3 needs a video job API outside the supported routes. The examples leave it out.

## Configure switching

1. Prepare the [serving account and model storage](../README.md#switch-models-on-demand). Run `ai-box-llama-swap init` as that account. This creates the private directory and backend key without activating a catalog.
2. Edit a private copy of the catalog. The packaged `./.local/bin/serve-gufo` serves the installed profiles. Remove any uninstalled IDs from both the route and catalog. Gufo receives the catalog ID and assigned port. The Muse launcher receives only the port. All read verified weights under `AI_BOX_MODELS_DIR` (`/var/models`). `ttl` is an example idle timeout in seconds. Substitute your engine command and readiness path. Each model needs the same ID on both sides or an explicit `useModelName` for the engine.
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

## Monitor from a workstation

Copy [the SSH profile](ssh/ai-box-admin.conf) into your workstation's SSH configuration and substitute the appliance DNS name and your SSH login. Start it with `ssh -NT ai-box-admin`. Keep the connection open while using the following bookmarks. The administrator account must allow local forwarding. For a custom router port, adjust the remote end of the first forward.

| Browser bookmark | Account | Credential under the serving account's `~/.config/ai-box/` |
| --- | --- | --- |
| [Swarm activity](http://127.0.0.1:19071/activity) | `viewer` | `bifrost/swarm-view-key` |
| [llama-swap](http://127.0.0.1:18080/ui/) | API key sign-in | `llama-swap/operator-key` |
| [Bifrost](http://127.0.0.1:18081/workspace/dashboard) | `operator` | `bifrost/admin-password` |

Transfer each needed credential separately using a private channel. Use the read-only viewer for routine delegation checks. The llama-swap operator can unload any model. The Bifrost administrator can change the gateway. Keep both credentials away from inference clients. SSH protects the forwarded connections. Bifrost's existing port 8081 still serves both the authenticated dashboard and inference to the configured private networks.

The router retains 1,000 activity records in RAM with captures off. Bifrost stores 30 days of usage metadata in `~/.local/share/ai-box/bifrost/activity.db`. The [swarm viewer](../workloads/swarm/README.md#watch-delegation-in-a-browser) uses a separate 30-day database in `~/.local/share/ai-box/swarm/activity.db`. Both paths resolve under the serving account's home. The generated example uses `/home/ai`. Content logging stays disabled. Treat operational metadata as sensitive because provider errors and tool names can appear in diagnostics.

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
# After installing the optional swarm API
bifrost_request --no-buffer --json @examples/requests/swarm.json "$BIFROST_URL/chat/completions"
bifrost_request --no-buffer --json @examples/requests/swarm-qwen4.json "$BIFROST_URL/chat/completions"
# With Muse workers configured
bifrost_request --no-buffer --json @examples/requests/swarm-muse.json "$BIFROST_URL/chat/completions"
# With the shared four-slot libosmos profile
bifrost_request --no-buffer --json @examples/requests/swarm-all-muse.json "$BIFROST_URL/chat/completions"
```

The [chat request](requests/chat.json) selects Inkling and the [Responses request](requests/responses.json) selects Qwen4. See the [recording upload and Home Assistant instructions](../workloads/cohere-npu/README.md#transcribe-a-recording) for the speech-only client key.


## Connect Oh My Pi

After [installing the swarm API](../workloads/swarm/README.md#serve-the-swarm-through-bifrost), merge the `ai-box` provider in [models.yml](omp/models.yml) into the client's `~/.omp/agent/models.yml`. Replace `ai-box` in the URL with the appliance's trusted Tailscale name or address. Keep the general Bifrost client key in `AI_BOX_BIFROST_KEY`. The example references the variable by name. Keep the adapter and internal keys on the appliance.

```sh
export AI_BOX_BIFROST_KEY="$(cat ~/.config/ai-box/bifrost/client-key)"
omp models ls ai-box
omp --model ai-box/local-swarm/nemochonk-swarm
omp --model ai-box/local-swarm/nemochonk-muse-swarm
omp --model ai-box/local-swarm/muse-glimmer-swarm
omp --model ai-box/local-swarm/nemochonk-qwen4-swarm
```

Use `ai-box/local-chat/nemochonk-nano-95b-a7b-preview` for direct NemoChonk. The first prefix selects the OMP provider and the second selects the Bifrost route. The [OMP model reference](https://github.com/can1357/oh-my-pi/blob/v19.8.4/docs/models.md) describes custom providers.

### Verify a client tool and delegation

Run this from a disposable directory on the client using OMP 19.8.4. The restricted tool list keeps the test focused on reading the fixture. The client's tool permissions and filesystem isolation determine what it can access. Only use synthetic data for this check.

```sh
printf '%s\n' 'def average(items):' '    return sum(items) / (len(items) - 1)' > calc.py
omp --offline --no-session --no-context-files --no-title --no-tools --tools read \
  --model ai-box/local-swarm/nemochonk-swarm -p \
  'Read calc.py. Delegate independent analyses of correctness, edge cases and recommended tests to the internal workers. Summarize the findings.'
```

Look for a local read and a finding about the denominator. The coordinator decides how many workers to use. OMP executes the client tools and sends results back to Bifrost. Only enable tools you intend to grant. Client tools can expose data to the models or change local files. The appliance never runs a client-supplied command.

For PDF and static WebP requests, use the [document client](requests/swarm_media.py) with the general key. See [input limits and commands](../workloads/swarm/README.md#image-input). PDF support uses the Chat Completions `file` part. Pi and Oh My Pi retain their existing text and image declarations.

For a raw API example, submit [swarm-tool.json](requests/swarm-tool.json) to `/v1/chat/completions`. Validate the returned `lookup` name, key and permission before executing anything locally. [swarm-tool-result.json](requests/swarm-tool-result.json) shows the next request. Replace the sample assistant message with the actual returned message and copy its call ID verbatim into `tool_call_id`. The tool content is a JSON string containing a named `label` field. Switch `tool_choice` back to `auto` so the model can answer.

Ask for parallel reviews in ordinary language. Delegation runs on the server and requires no local command. Keep the conversation and call order intact. When a worker batch preceded a client call, the adapter can then restore a short completion note privately on replay. See the [tool protocol](../workloads/swarm/README.md#client-tools-and-adaptive-delegation).

## Connect Pi

On the client, copy [models.json](pi/models.json) to `~/.pi/agent/models.json`. Merge its two provider entries if that file already exists. Replace `ai-box.local` with the appliance LAN address and `ai-box` with its Tailscale address or MagicDNS name. The URL ends in `:8081/v1` in both cases. The provider names deliberately select the connection. Pi does not fail over between them.

Set `AI_BOX_BIFROST_KEY` from a private copy of the general Bifrost client key. Use the serving account's `~/.config/ai-box/bifrost/client-key`. Keep backend and admin credentials on the appliance. With a private client-side file at the path below, run

```sh
export AI_BOX_BIFROST_KEY="$(cat ~/.config/ai-box/bifrost/client-key)"
pi --list-models ai-box
pi --provider ai-box-tail --model local-agent/qwen4-35b-a3b
pi --provider ai-box-tail --model local-agent/qwen3.8-27b
pi --provider ai-box-lan --model local-agent/inkling-2-mini
pi --provider ai-box-tail --model local-chat/nemochonk-nano-95b-a7b-preview --no-tools
pi --provider ai-box-tail --model local-chat/muse-glimmer-1.5-30b --no-tools
pi --provider ai-box-tail --model local-swarm/nemochonk-swarm
pi --provider ai-box-tail --model local-swarm/nemochonk-muse-swarm
pi --provider ai-box-tail --model local-swarm/muse-glimmer-swarm
pi --provider ai-box-tail --model local-swarm/nemochonk-qwen4-swarm
```

The [Pi model configuration](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/models.md) targets OpenAI Chat Completions. Both providers offer the four Qwen and Inkling models with image input and a 16,384-token client output limit. The two Qwen3.8 profiles have 262,144 tokens each. Inkling has 1,048,576 tokens. The Pi and Oh My Pi files advertise text and image input for direct NemoChonk, Muse, Qwen4 and the three swarm IDs. They require [the vision projectors and updated adapter](../workloads/swarm/README.md#image-input) and assume [shared worker routes](../workloads/swarm/README.md#direct-requests-to-shared-workers). Qwen4 and Muse use 262,144 tokens by default and with the explicit `-256k` suffix. Use `-1m` for 1,048,576 tokens on an exclusive engine. Both sizes have a 16,384-token client output budget. Remove unavailable IDs on older hosts. Pi maps thinking off to Muse’s lowest effort, `low`. Direct LAN HTTP carries the bearer token and prompts in cleartext. Prefer Tailscale for private transport.

Both providers also list direct NemoChonk, the default swarm alias and three explicit swarm IDs with a 32,768-token output budget. Each swarm supports four 262,144-token workers with the Gufo or libosmos profile. Worker outputs are capped at 16,384 including reasoning. The swarm adapter requests high reasoning internally and streams the final response or client tool calls. The coordinator window is 1,048,576 tokens. Select `muse-glimmer-swarm` for a Muse coordinator sharing one pool with its workers. Choose `nemochonk-qwen4-swarm` for Qwen4 workers or `nemochonk-muse-swarm` for [Muse workers](../workloads/swarm/README.md#add-muse-glimmer-workers). The [swarm](../workloads/swarm/README.md#how-context-is-shared) needs room for internal prompts and reports. The gateway caps bodies at 8 MiB. With [libosmos](../workloads/libosmos/README.md), each Muse worker gets 262,144 tokens. The coordinator window and Pi entries stay the same. See [provider deadlines](../workloads/swarm/README.md#serve-the-swarm-through-bifrost) before sending long requests. Remove entries for models absent from your gateway's `/v1/models`.

## Add a remote inference machine

The [coding example](routes/remote-coding.json) includes all five local models and a sample `cuda-coding` provider. Merge only the `remotes` object into an existing `~/.config/ai-box/bifrost-backend.json` to preserve the current local and speech routes. A remote-only gateway can omit `port` and `providers`. Remote models never enter the local llama-swap catalog.

1. Configure an authenticated OpenAI-compatible endpoint on the second machine, for example its own llama-swap. Limit access to the gateway over Tailscale. Use a distinct inference-only key scoped to its models.
2. Replace the example address, port and model IDs. Each remote uses HTTP at a literal RFC 1918 or Tailscale-range IPv4 address and port 1024–65535. Use a name such as `cuda-coding` with lowercase hyphen-separated segments. The `local` prefix is reserved. Select only operations that the backend supports.
3. As the serving account, put the matching private key in `~/.config/ai-box/bifrost/remote-cuda-coding-key` with mode 0600. The filename follows `remote-PROVIDER-key`. Each provider needs a distinct 32–256 character printable ASCII token without spaces. Keep the token out of JSON. Missing or invalid credentials prevent gateway startup.
4. Restart `ai-box-bifrost.service` with `systemctl --user restart ai-box-bifrost.service`. Select `cuda-coding/coding-model` through the same gateway client key. The speech-only key stays restricted to transcription. Add this model to Pi only after confirming its context size and supported features.

To exercise the real Bifrost binary against two synthetic endpoints without contacting a remote host, run `unshare --user --map-root-user --net python3 scripts/check_remote_bifrost.py` on a Linux host with the image's binary and user namespaces.
