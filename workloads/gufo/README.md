# Gufo models through llama-swap

This operator-managed workload runs Gufo behind the image's llama-swap Quadlet and Bifrost gateway. The four Qwen and Inkling profiles use DFlash2 and vision. NemoChonk uses MTP and vision. All request native context per session. Qwen4 and Inkling each use two 1,048,576-token slots. Qwen3.8 27B uses four 262,144-token slots and Flash Next uses two 262,144-token slots. See [native context verification](../../../ucore-strix-halo-ai-docs/knowledge/operations/gufo.md#native-context-verification) for the limits of the measurements.

| Bifrost model | Unsloth quantization | Model profile |
| --- | --- | --- |
| `local-chat/nemochonk-nano-95b-a7b-preview` | UD-Q4_K_XL | [NemoChonk Nano](profiles/nemochonk-nano-95b-a7b-preview.json) |
| `local-agent/qwen3.8-flash-next` | UD-Q4_K_XL | [Qwen3.8 Flash Next](profiles/qwen3.8-flash-next.json) |
| `local-agent/qwen3.8-27b` | UD-Q8_K_XL | [Qwen3.8 27B](profiles/qwen3.8-27b.json) |
| `local-agent/qwen4-35b-a3b` | UD-Q4_K_XL | [Qwen4 35B-A3B](profiles/qwen4-35b-a3b.json) |
| `local-agent/inkling-2-mini` | UD-Q4_K_XL | [Inkling 2 Mini](profiles/inkling-2-mini.json) |

The [engine definition](engine.json) pins Gufo 0.44.0 by OCI digest. Each profile pins model assets by Hugging Face revision, size and SHA-256. The [launcher](serve-gufo) joins the authenticated llama-swap container's network namespace. Gufo ignores API keys, so it listens only on private loopback at its assigned port. The router alone publishes its listener on host loopback. Bifrost remains the client endpoint on port 8081.

## Prepare the account

The host needs working AMD render and KFD devices, enforcing SELinux, the image's `strix_rocm` policy, rootless Podman, crun and pasta. Provision the dedicated serving account and storage as administrator.

```sh
sudo ai-box-provision --serving YOUR_SERVICE
sudo ai-box-provision --model-storage
```

The updated provisioning helper installs a per-account systemd drop-in with `LimitMEMLOCK=infinity` and raises the existing user manager's limits in place. It does not launch inference workloads. A changed helper is commissioned on the next image boot. For the earlier image, install [the temporary drop-in](99-ai-box-gufo.conf) under `/etc/systemd/system/user@UID.service.d/`, reload the system manager and raise the running manager's limit with administrator `prlimit`. Keep any existing speech memory-limit configuration in place.

## Download and install

Use a host helper that supports the catalog field `"network": "router"`. Older renderers reject that field. Copy this directory into a private directory accessible to the serving account. Run all remaining commands in that account's session with its own `HOME`, `XDG_RUNTIME_DIR` and user D-Bus.

```sh
umask 077
python3 -I download.py --model qwen3.8-27b
podman pull ghcr.io/gufo-org/toolboxes/gufo-runtime@sha256:c8700c98daa1d75c2b3a719f08ef2a56f827a84e43d633d6c8288b3e6d9ea7d1
python3 -I install.py --model qwen3.8-27b --activate
```

Use the same selection for both commands. Repeat `--model` for a subset or omit it from both commands to install all profiles. Activation briefly stops the router and restarts the gateway to apply route changes. The Qwen3.8 27B assets total 33.53 GB. Allow roughly 66 GB of free space for the ranged download and assembly.

The downloader resumes private partials, uses bounded concurrent byte ranges for large shards, and checks the assembled bytes before renaming them into model inputs. The installer verifies the assets again, installs the launcher in `~/.local/bin/serve-gufo` and saves the profiles under `~/.local/share/ai-box/gufo/`. Models live under `/var/models/llm/MODEL_ID/`. To use an existing download staging directory, pass `--assets /path/to/staging` to the installer. Verified files move on the same filesystem.

Existing explicit providers, speech routing and unrelated catalog entries are preserved. The installer grants NemoChonk on `local-chat` and Qwen and Inkling on `local-agent`, updates the matching llama-swap entries and keeps installed profiles outside the selection. Reinstall all models together to change the shared runtime digest. A legacy port-only installation also retains the `local/` prefix for the agent models. Private route and catalog backups are saved under `~/.config/ai-box/backups/`. Existing credentials are reused.

## NemoChonk coordinator

The [Gufo model guide](https://github.com/gufo-org/gufo/blob/v0.44.0/docs/models/nemochonk-nano.md) pairs two `UD-Q4_K_XL` shards with a separate `Q8_0` MTP head. The [Unsloth release](https://huggingface.co/unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF/tree/25d0e9572ce7fec24a70273d1b1e745f5f052290) also supplies `mmproj-BF16.gguf` for images. Keep all four files (60.29 GB). The Q8_0 file supplies speculative tokens. The old `UD-Q8_K_XL` target is unnecessary. This multimodal profile configures ten slots with a 1,048,576-token context each. The swarm API admits one orchestration at a time.

After pulling the pinned runtime above, run these commands as the serving account for a standalone installation.

```sh
python3 -I download.py --model nemochonk-nano-95b-a7b-preview
python3 -I install.py --model nemochonk-nano-95b-a7b-preview --activate
python3 -I verify.py --model nemochonk-nano-95b-a7b-preview --output "$HOME/.local/share/ai-box/gufo/nemo-check.json"
```

For an existing [swarm](../swarm/README.md), stop the adapter and router before changing launchers. Install without `--activate` and reapply the paired configuration and adapter. The installer recognizes the former Strata launcher and stop command, retains the public ID and keeps the paired coordinator resident. Verify both swarm routes before deleting the retired target. Keep the MTP head and unrelated Qwen weights. The swarms send `reasoning_effort: high` internally. For equivalent direct chat set that field on the request. See [host evidence](../../../ucore-strix-halo-ai-docs/knowledge/operations/gufo.md#nemochonk-coordinator).

## Qwen3.8 Flash Next

The [Gufo 0.44.0 model guide](https://github.com/gufo-org/gufo/blob/v0.44.0/docs/models/qwen3.8-flash-next.md) specifies Unsloth `UD-Q4_K_XL`. The downloader keeps all four shards together. Gufo receives the first shard, incoai’s `Q4_K_M` DFlash2 drafter and the BF16 projector. The six files total 112.60 GB. Allow 225.3 GB for downloads and temporary assembly. The optional MTP file is unnecessary.

Run the following as the serving account after preparing the runtime above.

```sh
python3 -I download.py --model qwen3.8-flash-next
python3 -I install.py --model qwen3.8-flash-next --activate
python3 -I verify.py --model qwen3.8-flash-next --output "$HOME/.local/share/ai-box/gufo/flash-next-check.json"
```

The [Gufo CLI](https://github.com/gufo-org/gufo/blob/v0.44.0/docs/cli/serve.md) defaults to native context. This profile sets `--context 262144` explicitly and leaves YaRN off. It keeps the two sessions from Gufo’s example, which uses a shorter 32,768-token context.

On the 116 GiB GTT appliance, seven short generations overlapped. Eight sessions failed to load. Three 262,080-token requests finished without shared-state waits, while four required waiting. A fifth request timed out through Bifrost. See [Flash Next capacity and generation measurements](../../../ucore-strix-halo-ai-docs/knowledge/operations/gufo.md#flash-next-capacity-and-generation) for per-session speeds and long-prompt behavior.

## Add a profile

Add `profiles/MODEL_ID.json` to the workload directory. The filename supplies the public ID. Reserve `qwen4-35b-a3b-worker` for the [swarm](../swarm/README.md). Use an ASCII letter or digit first, then letters, digits, underscores, dots or hyphens, up to 128 characters. Copy a nearby profile and replace its settings and asset pins. Follow the [Gufo model guide](https://github.com/gufo-org/gufo/blob/v0.44.0/docs/models/qwen3.8-27b.md) for supported quantizations and draft combinations.

- `model` names a pinned GGUF path relative to this model's directory. Use the first shard for split weights. List **every** shard, drafter and projector under `files` with `path`, `repo`, full commit `revision`, byte `size` and `sha256`. Use plain relative paths without traversal or symlinks.
- Set `context` in tokens per session and `sessions` to the number Gufo should allocate. Optional `ttl` defaults to 900 seconds, `memory_gib` to 116 and `cache_ram_bytes` to 4294967296. Check GPU memory separately.
- For text-only operation omit `projector`. Speculation defaults to `off`. For `dflash2` or `dspark` set `speculative` and a matching `drafter`. For `mtp` supply a drafter unless the target includes its own MTP block. Only use modes supported by that model.
- Run the download and install commands above with the new ID, then run `python3 -I verify.py --model MODEL_ID --output "$HOME/verification.json"`. The live verifier exercises the packaged chat, Responses, structured output and tool capabilities. Adjust client-side model lists such as Pi separately if needed.

The installer builds a private `~/.local/share/ai-box/gufo/profiles.json` snapshot for the launcher and verifier. Keep the source profiles for future updates. A profile contains data only. The launcher owns container privileges, GPU access, network settings and the Gufo command. Adding a compatible model requires no Python or OS image change.

## Runtime behavior

Activation stops and moves an existing `ai-box-llama.container` into the private backup directory. This retires the earlier managed inference service so it cannot restart at boot and compete for the GPU. Its model files and credentials remain available for rollback.

llama-swap's companion starts the foreground launcher when a model is requested. Standalone models occupy the GPU exclusively. In a swarm, NemoChonk can share it with one worker engine. Session count and context come from the active profile. Changing models stops the engine before the next model starts. An idle model unloads after its configured TTL. The gateway remains available during loading and swaps.

The engine receives only KFD, the render node and its read-only model directory. It runs with dropped capabilities, no new privileges, a read-only root filesystem and the `strix_rocm.process` SELinux type. Gufo shares only the network with the router. Any process joining that namespace can reach Gufo without authentication. Limit membership to trusted workloads. The launcher mounts no credentials. Treat forwarded HTTP headers, including the inference bearer token, as visible to the engine. Bounded private Podman logs remain available for startup diagnostics.

Flash Next uses Gufo’s automatic prompt cache (`cache_ram_bytes: 0`) and two sessions. The other profiles use a 4 GiB cache. All use the default 116 GiB container memory limit with no additional container swap. Podman applies this limit when the engine starts. An explicit `memory_gib` overrides it. The limit does not reserve RAM or change the GPU's mapping budget.

With the earlier 65,536-token profiles and [116 GiB GTT](../../README.md#gpu-memory-on-the-128-gib-appliance), direct Gufo tests completed 40 near-full 64K requests for Qwen4, 19 for Inkling and 9 for Qwen3.8 27B without intervention or shared-state waits. The larger tests raised the HTTP connection limit in disposable containers. Qwen3.8 completed 10 and 11 only with help releasing the model files' cached pages after stalls. The earlier 62.54 GiB GTT results were 15, 8 and 4 respectively.

A busy slot can be waiting. Check `gufo_shared_state_waits_total` alongside `/slots`, host `MemAvailable` and AMDGPU `mem_info_gtt_used`. The current routing stack also has a 10-request llama-swap limit per model and a 600-second Bifrost backend timeout. See [measured session limits](../../../ucore-strix-halo-ai-docs/knowledge/operations/gufo.md#session-limits-at-64k) before changing the profile.

Clients use the Bifrost client key and `http://BOX:8081/v1`. Responses requests use `store: false` with client-managed history. Inkling can still return a short reasoning segment when the lowest effort is requested.

## Benchmark simultaneous generation

Run as the serving account with the router and gateway active. This sends a warm-up followed by synchronized streaming requests through Bifrost. It uses synthetic prompts, greedy sampling and thinking disabled for the benchmark only. The session count in the installed profile stays unchanged.

```sh
python3 -I benchmark_sessions.py --model qwen3.8-flash-next --requests 2 --tokens 512
```

`ttft_s` measures time to the first output chunk. Per-stream `decode_tps` divides completion tokens after the first by the elapsed time between first and last output. Aggregate `decode_tps` uses the sum of those token counts over the entire output interval. `end_to_end_tps` includes prefill and queuing. Compare `peak_overlapping_streams` with the number requested to identify queuing. Speculation can deliver several tokens per chunk, so these client measurements are approximate.

## Verify and operate

Inkling retains a reasoning phase at its lowest effort. The verifier gives each synthetic request a 64-token reasoning budget and checks the final answer as well as streaming. This is a test request setting. The installed models retain their normal thinking defaults.

For Gufo's custom request fields, this Bifrost build requires the header `x-bf-passthrough-extra-params: true` and a top-level JSON field such as `"reasoning_budget_tokens": 256`. The nested `extra_params` form did not forward this field in the live test. Without the header, the gateway filters it out. Set `max_tokens` high enough for reasoning and the final answer.

```sh
python3 -I verify.py --output "$HOME/.local/share/ai-box/gufo/verification.json"
systemctl --user status ai-box-llama-swap.service ai-box-swap-engines.service ai-box-bifrost.service
```

By default the verifier exercises all installed Gufo profiles through Bifrost and reloads the first if more than one is installed. Use `--model` to select or repeat IDs. It checks arithmetic, streamed responses, the configured sessions and context, optional speculation and vision, Responses, tool calls, JSON output and long-context recall. The verifier targets 66,000 input tokens per request. It tests all configured sessions together for short generations. For the slower Qwen3.8 27B prefill it limits simultaneous long requests to two to stay within the gateway timeout. It checks gateway and router credentials, compares the two containers’ network namespaces and verifies the assigned engine port is unreachable from host loopback. The verifier runs diagnostics with `podman unshare nsenter` inside the router namespace. The report includes counts and settings without credentials, generated responses or raw prompts. These checks require real model files and a working GPU and are separate from the model-free unit tests.

To inspect private listeners as the serving account while a model runs, use

```sh
router_pid=$(podman inspect -f '{{.State.Pid}}' ai-box-llama-swap)
podman unshare nsenter --net="/proc/$router_pid/ns/net" ss -lnt
```

For startup diagnostics, inspect the private Podman logs of `ai-box-gufo-MODEL_ID` while that model is loading. The launcher removes its container after unloading. Stop the router to stop the active model.

```sh
systemctl --user stop ai-box-llama-swap.service
```

To roll back, stop the router, restore the backed-up route, catalog, installed snapshot and launcher (mode 0700), restore the profile helper if previously present, then restart the router and gateway. Preserve weights and credentials. Review the [canonical deployment notes](../../../ucore-strix-halo-ai-docs/knowledge/operations/llama-swap.md) for the appliance's broader limits.
