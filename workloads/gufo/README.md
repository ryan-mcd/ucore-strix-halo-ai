# Gufo models through llama-swap

This operator-managed workload supplies Qwen4 35B-A3B and Inkling 2 Mini through the image's llama-swap Quadlet and Bifrost gateway. Both profiles use Unsloth UD-Q4_K_XL weights, 65,536 tokens per session, three sessions and DFlash2 speculative decoding. The profiles include their vision projectors.

The [manifest](profiles.json) pins Gufo 0.42.0 by OCI digest and every model asset by Hugging Face revision, size and SHA-256. The [launcher](serve-gufo) joins the authenticated llama-swap container's network namespace. Gufo ignores API keys, so it listens only on private loopback at its assigned port. The router alone publishes its listener on host loopback. Bifrost remains the client endpoint on port 8081.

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
python3 -I download.py
podman pull ghcr.io/gufo-org/toolboxes/gufo-runtime@sha256:da68a18fa6e9253d8ca1f1543c1a64fbcb3163004b234aff6e08d902399368cc
python3 -I install.py --activate
```

The downloader resumes private partials, uses bounded concurrent byte ranges for large shards, and checks the assembled bytes before renaming them into model inputs. The installer verifies the assets again, installs the launcher in `~/.local/bin/serve-gufo` and saves the profiles under `~/.local/share/ai-box/gufo/`. Models live under `/var/models/llm/MODEL_ID/`. To use an existing download staging directory, pass `--assets /path/to/staging` to the installer. Verified files move on the same filesystem.

Existing explicit providers, speech routing and unrelated catalog entries are preserved. The installer adds `local-agent/qwen4-35b-a3b` and `local-agent/inkling-2-mini`. A legacy port-only installation also retains the `local/` prefix for these models. Private route and catalog backups are saved under `~/.config/ai-box/backups/`. Existing credentials are reused.

## Runtime behavior

Activation stops and moves an existing `ai-box-llama.container` into the private backup directory. This retires the earlier managed inference service so it cannot restart at boot and compete for the GPU. Its model files and credentials remain available for rollback.

llama-swap's companion starts the foreground launcher when a model is requested. Only one model occupies the GPU at a time. Each loaded model admits three concurrent sessions, each with a 64K context. Changing models stops the engine before the next model starts. An idle model unloads after 900 seconds. The gateway remains available during loading and swaps.

The engine receives only KFD, the render node and its read-only model directory. It runs with dropped capabilities, no new privileges, a read-only root filesystem and the `strix_rocm.process` SELinux type. Gufo shares only the network with the router. Any process joining that namespace can reach Gufo without authentication. Limit membership to trusted workloads. The launcher mounts no credentials. Treat forwarded HTTP headers, including the inference bearer token, as visible to the engine. Bounded private Podman logs remain available for startup diagnostics.

Gufo has a 4 GiB prompt cache budget, three sessions, a 96 GiB container memory limit and no additional container swap. GPU allocations are not completely accounted by container memory limits. Measure concurrent sessions and long contexts on the target. The current host GTT limit can constrain GPU allocations independently of available system RAM.

Clients use the Bifrost client key and `http://BOX:8081/v1`. Responses requests use `store: false` with client-managed history. Inkling can still return a short reasoning segment when the lowest effort is requested.

## Verify and operate

Inkling retains a reasoning phase at its lowest effort. The verifier gives each synthetic request a 64-token reasoning budget and checks the final answer as well as streaming. This is a test request setting. The installed models retain their normal thinking defaults.

For Gufo's custom request fields, this Bifrost build requires the header `x-bf-passthrough-extra-params: true` and a top-level JSON field such as `"reasoning_budget_tokens": 256`. The nested `extra_params` form did not forward this field in the live test. Without the header, the gateway filters it out. Set `max_tokens` high enough for reasoning and the final answer.

```sh
python3 -I verify.py --output "$HOME/.local/share/ai-box/gufo/verification.json"
systemctl --user status ai-box-llama-swap.service ai-box-swap-engines.service ai-box-bifrost.service
```

The verifier exercises Qwen, Inkling and Qwen again through Bifrost. It checks arithmetic, streamed responses, three simultaneously processing sessions, 64K session settings, speculative draft and acceptance counters, Responses, JSON output and recall from a prompt exceeding 60,000 tokens. It checks gateway and router credentials, compares the two containers’ network namespaces and verifies the assigned engine port is unreachable from host loopback. The verifier runs diagnostics with `podman unshare nsenter` inside the router namespace. The report includes counts and settings without credentials, generated responses or raw prompts. These checks require real model files and a working GPU and are separate from the model-free unit tests.

To inspect private listeners as the serving account while a model runs, use

```sh
router_pid=$(podman inspect -f '{{.State.Pid}}' ai-box-llama-swap)
podman unshare nsenter --net="/proc/$router_pid/ns/net" ss -lnt
```

For startup diagnostics, inspect the private Podman logs of `ai-box-gufo-MODEL_ID` while that model is loading. The launcher removes its container after unloading. Stop the router to stop the active model.

```sh
systemctl --user stop ai-box-llama-swap.service
```

To roll back, stop the router, restore the backed-up route and catalog, and restart the gateway. Preserve weights and credentials. Review the [canonical deployment notes](../../../ucore-strix-halo-ai-docs/knowledge/operations/llama-swap.md) for the appliance's broader limits.
