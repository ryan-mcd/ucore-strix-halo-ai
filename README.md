# Strix Halo AI box

Headless uCore image for the Framework Desktop and operator-managed containers. The platform is a development candidate; production trust, build isolation, network policy and hardware qualification remain incomplete.

The canonical guides, OKF second brain, and security evaluation have moved to the sibling documentation checkout:

- [Documentation and deployment guide](../ucore-strix-halo-ai-docs/README.md)
- [Knowledge entry point](../ucore-strix-halo-ai-docs/knowledge/index.md)
- [Security assessment](../ucore-strix-halo-ai-docs/knowledge/security/assessment.md)
- [Detailed findings and remediation](../ucore-strix-halo-ai-docs/knowledge/security/findings.md)

These links expect the two directories side by side. The documentation destination has not been published to a remote repository by this task.

## Implementation

`Containerfile` and `build_files/build.sh` define the host. Podman and Quadlet are available for containers you deploy. The image ships Bifrost, optional llama-swap routing and host provisioning. Operators supply inference engines, model files and launchers.

The compatibility target is the whole Framework Desktop, using working Bluefin as the reference. The image includes Fedora hardware support/firmware, network backends, Mesa graphics/video, ALSA/PipeWire audio, storage diagnostics and USB4 authorization tooling. Build checks cover graphics, NPU, networking, Bluetooth, audio, NVMe, USB/USB4, input, thermal monitoring and TPM module availability on x86_64. Boot, display/audio outputs, expansion cards, power management and firmware updates still require actual platform acceptance. See [hardware support and installation](../ucore-strix-halo-ai-docs/knowledge/hardware/support.md). These additions apply to the built appliance image; an already downloaded stock Fedora CoreOS live ISO is a separate environment and does not acquire them.

## GPU memory on the 128 GiB appliance

The [bootc profile](system_files/usr/lib/bootc/kargs.d/90-ai-box-gtt.toml) requests a 116 GiB GPU mapping limit on x86_64. It assumes 4 KiB pages and applies to every x86_64 deployment of this image. Remove or resize it before building for smaller machines. Each Gufo container has a 116 GiB container cap. All engines share the same physical RAM. Monitor host memory under load.

On an existing rpm-ostree host, inspect `rpm-ostree kargs` for overrides to `ttm.pages_limit` and `amdgpu.gttsize`. With both absent, stage the TTM setting once and reboot when ready. AMDGPU follows TTM by default on the tested kernel.

```sh
sudo rpm-ostree kargs --append-if-missing=ttm.pages_limit=30408704
sudo systemctl reboot
```

After reboot, check `ai-box doctor` or `cat /sys/class/drm/renderD*/device/mem_info_gtt_total` for `124554051584` bytes on the AMD GPU. Recheck after kernel changes. See [verification and rollback](../ucore-strix-halo-ai-docs/knowledge/hardware/kernel-tuning.md).

## Prepare a serving account

Create a dedicated unprivileged account, then run `sudo ai-box-provision --serving YOUR_SERVICE`. The helper grants AMD render access, allocates subordinate IDs, enables linger, and checks rootless Podman. `sudo ai-box-provision --check` verifies access. Run `ai-box doctor` as the serving account to see host diagnostics. A fresh host can supply the account and `/etc/ai-box/serving-account` through [Butane](../ucore-strix-halo-ai-docs/knowledge/operations/provisioning.md).

## Configuration examples

[Muse Glimmer 1.5 30B](workloads/muse/README.md) serves Unsloth `UD-Q4_K_XL` through llama.cpp Vulkan as `local-chat/muse-glimmer-1.5-30b`. Direct chat uses DFlash-2 and seven native 1,048,576-token slots. The [Muse swarm](workloads/swarm/README.md#add-muse-glimmer-workers) reuses the files with four 65,536-token slots behind `local-swarm/nemochonk-muse-swarm`. The [libosmos option](workloads/libosmos/README.md) runs those four workers on ROCm with Meta’s GGUFs and 262,144 tokens per worker.

[Gufo 0.44.0](workloads/gufo/README.md#nemochonk-coordinator) serves NemoChonk Nano as `local-chat/nemochonk-nano-95b-a7b-preview`. Both NemoChonk-led swarms use its Unsloth `UD-Q4_K_XL` target, `Q8_0` MTP drafter and native 1,048,576-token context with high reasoning effort. The [vLLM probe](workloads/vllm/README.md) is for offline compatibility testing only.

The [optional swarm](workloads/swarm/README.md) keeps NemoChonk loaded between requests and runs either Qwen4 or Muse Glimmer workers through the same authenticated API. The [optional Bifrost backend](workloads/swarm/README.md#serve-the-swarm-through-bifrost) exposes the workflow as `local-swarm/nemochonk-swarm` in [Oh My Pi](examples/README.md#connect-oh-my-pi), [Pi](examples/README.md#connect-pi) and other Chat Completions clients. That ID selects NemoChonk with Muse Glimmer workers when configured. The [all-Muse alternative](workloads/swarm/README.md#all-muse-alternative) uses `local-swarm/muse-glimmer-swarm` and swaps the pair for one libosmos engine. Use `local-swarm/nemochonk-muse-swarm` or `local-swarm/nemochonk-qwen4-swarm` to pin the worker model. NemoChonk can answer directly, request a client tool or delegate a batch of independent text tasks to the selected workers. The separate worker route uses up to four 262,144-token Qwen4 sessions and reuses the direct model’s files. Each coordinator call allows 32,768 output tokens and each worker has 16,384, including reasoning. Other language models remain exclusive.

The [Gufo workload](workloads/gufo/README.md) installs 4-bit Qwen4 and Inkling and [8-bit Qwen3.8 27B](workloads/gufo/profiles/qwen3.8-27b.json) with DFlash2 inside the authenticated llama-swap network namespace. Direct Qwen4 and Inkling each have two 1,048,576-token slots. Qwen3.8 27B has four 262,144-token slots. [Qwen3.8 Flash Next](workloads/gufo/profiles/qwen3.8-flash-next.json) uses the four Unsloth UD-Q4_K_XL shards, DFlash2 and an explicit native 262,144-token context. [Add another supported Gufo model](workloads/gufo/README.md#add-a-profile) with one JSON file.

[Choose a route and try sample requests](examples/README.md). The [combined Bifrost route](examples/ai-box/bifrost-backend.json) and [llama-swap catalog](examples/ai-box/llama-swap/config.json) mirror the serving account's `~/.config/ai-box/` directory. Separate [language-only](examples/routes/swap-only.json), [speech-only](examples/routes/speech-only.json) and [single-engine](examples/routes/single-backend.json) files cover smaller setups.

[Connect Pi over LAN or Tailscale](examples/README.md#connect-pi) using [models.json](examples/pi/models.json). [Add a remote coding machine](examples/README.md#add-a-remote-inference-machine) with a separate authenticated provider. Local model swaps do not manage remote engines.

## Route to an existing backend

As the serving account, configure `~/.config/ai-box/bifrost-backend.json` with the backend port, for example `{"port":8080}`. Configure your authenticated OpenAI-compatible engine to publish on `127.0.0.1` at that port and give it the same private backend key stored in `~/.config/ai-box/api-key`. Start or refresh Bifrost with `systemctl --user restart ai-box-bifrost.service` after setting up the route and key. The [Bifrost guide](../ucore-strix-halo-ai-docs/knowledge/operations/bifrost.md) covers credentials, client access and verification.

Bifrost serves IPv4 port `8081` behind the image's nftables guard and firewalld policy. Clients use its separate private client key. The gateway reuses existing credentials and can read the port from a legacy `~/.config/ai-box/config.json`. On a fresh host with no route file, the gateway skips startup.

[Monitor inference from a workstation](examples/README.md#monitor-from-a-workstation). Bifrost and the optional swarm adapter keep 30 days of private SQLite activity metadata under the serving account's `~/.local/share/ai-box/`. Usage history survives service restarts. Content logging and disk-based inference caching stay disabled.

Run `ujust` on the host to list image-provided operator recipes. `ujust tailscale enable` starts Tailscale and enables it at boot. Run `sudo tailscale up` to enroll the host in your tailnet. See the [Tailscale setup guide](../ucore-strix-halo-ai-docs/knowledge/operations/deploy.md#enable-tailscale).

## Switch models on demand

The image supplies a [rootless Podman Quadlet](system_files/usr/share/containers/systemd/users/ai-box-llama-swap.container) for llama-swap. Its generated user service skips startup unless **`/home/${serving_account}/.config/ai-box/llama-swap/config.json`** and the explicit Bifrost route both exist and are nonempty. The unit uses `%h` to resolve the serving account's home, including `/var/home` on uCore. A port-only Bifrost route continues to work with a single backend.

1. As administrator, after configuring the serving account, run `sudo ai-box-provision --model-storage` to create **`/var/models`** owned by that account with mode 0700. The helper leaves existing directories and files untouched and rejects symlinks, other owners and other modes. For a dedicated disk, mount it first and prepare its root with that owner and mode.
2. As the serving account, run `ai-box-llama-swap init` to verify storage and prepare the private config directory and backend key. It leaves the catalog absent on a fresh account. `ai-box doctor` reports model storage and KFD access. Operators place verified weights under `/var/models`.

Keep both JSON files private (mode 0600). Back up any existing route first. Use the [language-only route](examples/routes/swap-only.json) for `~/.config/ai-box/bifrost-backend.json` and edit the [catalog](examples/ai-box/llama-swap/config.json) for `~/.config/ai-box/llama-swap/config.json`. The examples illustrate five model IDs and two providers that share a single authenticated llama-swap port.

Clients select `local-agent/qwen4-35b-a3b` on port 8081 and llama-swap receives `qwen4-35b-a3b`. The `local-chat` provider can reuse that same process. Different launch settings require distinct IDs. Bifrost can translate Responses into Chat Completions on a chat-only provider. These settings select upstream operations and cannot enforce strict client URL restrictions.

Replace each command with a trusted foreground launcher. The companion user service `ai-box-swap-engines.service` runs the selected command on the host with `AI_BOX_MODELS_DIR` and an assigned port beginning at 10001. The router selects a model by opening its private pipe. It has no Podman socket, model mount or GPU access. Gufo and Muse entries set `"network": "router"`. They join the router's network namespace, bind the assigned port on private loopback and publish no engine port. Other launchers default to `"host"` and must authenticate their host-loopback endpoint. Permit the readiness probe and release the GPU on stop. Never put secrets in commands. See the [llama-swap guide](../ucore-strix-halo-ai-docs/knowledge/operations/llama-swap.md) for the launcher contract and verification.

For an existing native installation, stop the old service and move the private `~/.config/ai-box/llama-swap.json` catalog to `~/.config/ai-box/llama-swap/config.json` if the destination is absent. The old generated YAML files are ignored.

After freeing the router port and preparing the launchers, run as the serving account on the updated image.

```sh
ai-box-llama-swap check
systemctl --user daemon-reload
systemctl --user start ai-box-llama-swap.service
systemctl --user restart ai-box-bifrost.service
```

The check pulls the pinned container image if needed and validates the configuration with networking disabled. It never launches engines. The Quadlet joins the user manager's default target automatically. Restart llama-swap after catalog changes. Restart Bifrost when changing its route or credentials. To opt out, stop the router and move its `config.json` aside before the next login or boot. Restore the prior route and backend, then restart Bifrost.

## Always-on NPU speech recognition

The [Cohere Transcribe 2 Nano workload](workloads/cohere-npu/README.md) keeps FastFlowLM on the AMD NPU independently of llama-swap. Home Assistant and other applications use Bifrost's authenticated `POST /v1/audio/transcriptions` with model `local-stt/cohere-transcribe-2-nano`. Use the dedicated `~/.config/ai-box/bifrost/speech-client-key` to limit a client to transcription. The [Home Assistant setup](workloads/cohere-npu/README.md#home-assistant) uses the OpenAI Compatible custom integration.

The operator installer adds `"speech": true` to the serving account's Bifrost route and preserves existing providers. A speech-only installation uses `{"speech":true}`. The model stays outside the swap catalog. The host provides device policy and gateway support. The [speech workflow](.github/workflows/build-cohere-npu.yml) builds a [custom Ubuntu image](workloads/cohere-npu/Containerfile) separately from uCore and targets `ghcr.io/ryan-mcd/ucore-strix-halo-ai-cohere-npu`. The installer resolves the published image to a digest, downloads the model and installs one [rootless Quadlet](workloads/cohere-npu/ai-box-speech.container). The serving host needs no local image build.

## Upgrading from a managed inference image

An OS upgrade preserves files in the serving account's home. The old `~/.config/containers/systemd/ai-box-llama.container` can still start its existing workload. If you want to stop it, run the following as the serving account. The rename makes the file inactive and keeps it available for rollback.

```sh
systemctl --user stop ai-box-llama.service
mv -n ~/.config/containers/systemd/ai-box-llama.container ~/.config/containers/systemd/ai-box-llama.container.retired
systemctl --user daemon-reload
```

## Validate code

Python 3.11+ is required. Host validation and tests use only the standard library and do not require the documentation checkout:

```bash
python3 scripts/validate.py
python3 -m unittest discover -s tests -v
bash -n build_files/build.sh
```

Two tests also run the Podman user generator when installed. The [shared validation job](.github/workflows/validate.yml) requires it on Ubuntu 26.04. Podman 5.7 and 6.2 generate both services. Ubuntu 24.04's Podman 4.9 rejects `Entrypoint=` and `GroupAdd=`.

Documentation validation runs in the documentation project using its `requirements-dev.txt`. To explicitly validate both checkouts with an interpreter that has those dependencies, run `python3 scripts/validate.py --docs ../ucore-strix-halo-ai-docs`.

## Build

On a Linux builder with Podman and Just, run `just build`. CI validates the workflows, shell, configuration and tests, then builds an OCI image with Buildah on native AMD64. A fresh job copies, signs and verifies the candidate before updating release tags; it does not execute the candidate image. Publishing requires `SIGNING_SECRET` on the default branch. Pull requests, including Dependabot PRs, build without publishing or signing secrets.

Dependabot checks GitHub Actions, the uCore and Bifrost references in `Containerfile`, and the Ubuntu base in `workloads/cohere-npu/Containerfile`. CoreOS, Cohere and the [libosmos worker](workloads/libosmos/README.md) use a [shared publisher](.github/workflows/publish.yml) with separate GHCR destinations. Bifrost's `build_files/bifrost/source.json` preserves the original reviewed release baseline separately from the current build pin. Image builds check host hardware support, the provisioning unit, Podman networking, and the actual Bifrost binary against a synthetic authenticated backend. See [CI and dependency maintenance](../ucore-strix-halo-ai-docs/knowledge/operations/ci.md) for the release flow and validation limits.

The [Quadlet’s `Image=` line](system_files/usr/share/containers/systemd/users/ai-box-llama-swap.container#L16) pins the Linux AMD64 llama-swap OCI manifest. Maintain this digest manually. The image build checks user-unit generation without downloading llama-swap. On a test host with rootless Podman, the image's Bifrost binary and ports 10001–10003 free, run `python3 scripts/check_llama_swap.py` to exercise both real routers against disposable engines.
