# libosmos for Muse Glimmer workers and coordination

This opt-in serves `muse-glimmer-1.5-30b-worker` from one gfx1151 HIP engine. The [configuration](osmos.json) sets four lanes, 262,144 tokens per request including completion, a shared 1,048,576-token KV pool and Meta’s DFlash-2 drafter. Enable [shared direct requests](../swarm/README.md#direct-requests-to-shared-workers) to serve both 256K and standalone 1M Muse through this image. Without sharing, direct Muse and the three-worker profile use llama.cpp. Clients keep using `local-swarm/nemochonk-muse-swarm` through Bifrost. Only the internal credential needs worker access.

The [all-Muse swarm](../swarm/README.md#all-muse-alternative) uses the native `--ctx 1048576` launcher with four lanes and the same total KV budget. The adapter sets temperature 1.0, top-p 0.95 and top-k 64 on internal Muse calls, matching the engine configuration. Direct callers retain control of their own sampling.

The worker launcher also sets `--ctx 262144 --kv-tokens 1048576` so the four-worker limit is explicit even with an earlier 0.34.3 image. The [swarm budget and deadlines](../swarm/README.md#how-context-is-shared) depend on the active selector and installed slot count.

The [Meta release](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF/tree/916bf4e6737f6e99751310a7d4c569f21da516aa) provides the target, drafter and INT4 vision projector. Installation mounts a checked private copy of `osmos.json` read-only over the signed image default. The vision encoder uses a 1,024-token budget per image. URL fetching and persistent slots are disabled. Temporary files stay under the container's memory-backed `/tmp`. Reinstall with the new manifest and launcher before advertising image input.

## Install and select

Start with the [four-worker swarm](../swarm/README.md#add-muse-glimmer-workers). Run from this checkout as the serving account. Schedule a quiet period. If Muse is loaded as a worker, send a Qwen4 worker request to swap it out and keep NemoChonk loaded. Workers have no idle expiry. For upgrades, update the host Bifrost helper, the swarm CLI and the API adapter as described in the swarm setup. Restarting the gateway interrupts requests. The three Meta downloads need about 19.24 GB plus temporary range files. Keep the existing Unsloth files for direct chat and rollback.

```sh
umask 077
python3 -I workloads/libosmos/download_models.py
python3 -I workloads/libosmos/install.py
python3 -I workloads/swarm/benchmark.py --engine muse --workers 4 --tokens 256
python3 -I workloads/swarm/io_report.py
```

[Installation](install.py) verifies all three files against [the pinned manifest](assets.json), checks the four-worker catalog and runs the tokenizer check without a network or GPU. It pulls the GHCR manifest pinned in `IMAGE` if absent and checks its digest before using it. If the package is private, authenticate to GHCR as the serving account with read access before installing. A failed pull or check leaves the existing selection in place. It backs up a changed launcher under `~/.local/share/ai-box/libosmos/` and records the immutable local image ID there. On this release the Unsloth target passes the tokenizer check but GPU startup fails on missing RoPE metadata. Test a real request after every update.

To revert, first disable shared direct requests if configured. Swap out the Muse worker and run `python3 -I workloads/libosmos/install.py --restore`. This removes the selector. The next four-worker request starts llama.cpp. No gateway restart, route edit, Pi model entry or OS image update is required.

## Verify capacity

To test four near-full 256K prompts through Bifrost, start NemoChonk and the selected worker with the short benchmark above, then run the following as the serving account. Allow up to two hours for cold prefill. This uses the internal worker grant and does not exercise the coordinator’s section splitter.

```sh
python3 -I workloads/libosmos/verify_context.py --gateway
```

For an isolated comparison, run this during maintenance with only llama-swap and NemoChonk loaded. The probe uses the selected runtime with its normal GPU controls in a network namespace with no external interfaces. It may run longer than the gateway deadline. Avoid other inference until it exits.

```sh
systemd-run --user --wait --pipe --collect -p LimitMEMLOCK=infinity -p LimitCORE=0 \
  /usr/bin/python3 -I "$PWD/workloads/libosmos/verify_context.py"
```

It checks four distinct recall answers, per-request token counts, elapsed time, GPU memory samples, engine process writes, cgroup swap and coordinator PID. See the [appliance measurements](../../../ucore-strix-halo-ai-docs/knowledge/runtimes/muse-glimmer.md#four-worker-libosmos-comparison). This is a capacity check. Use the earlier streaming benchmark for API latency and throughput.

## Release and redistribution

The [workflow](../../.github/workflows/build-libosmos.yml) runs the same [build](build.sh) as a local developer. It downloads the [libosmos v0.34.3 archive](https://github.com/mrsirg97-rgb/libosmos/releases/tag/v0.34.3) and [locked source and notice files](sources.json). Compilation and packaging use the digest-pinned Ubuntu 24.04 ROCm SDK without network access. The final scratch image includes two executables, their dynamic libraries, loopback configuration, notices, a CycloneDX file inventory and source archives. Model weights, the drafter, credentials and the SDK toolchain stay out of the runtime. Obtain [Meta's files](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF/tree/916bf4e6737f6e99751310a7d4c569f21da516aa) separately.

On trusted default-branch releases the [shared publisher](../../.github/workflows/publish.yml) signs and verifies the manifest with Cosign before promoting `latest`, `latest-YYYYMMDD` and `sha-<commit>` in `ghcr.io/ryan-mcd/ucore-strix-halo-ai-libosmos`. A separate job pulls by digest and runs both binaries without a GPU or weights. After checking that job and the publication summary, update the digest in [install.py](install.py) in a separate commit. The installer trusts the reviewed pin. It does not fetch a signing key or run Cosign locally. Starting the worker uses the selected local ID with `--pull=never`. Running `workloads/libosmos/build.sh` for development leaves that selection unchanged.

For an independent check before installation, use Cosign and a trusted copy of the [project public key](../../../ucore-strix-halo-ai-docs/cosign.pub). From the implementation checkout with the documentation checkout alongside it, run the following.

```sh
image=$(sed -n "s/^IMAGE = '\(.*\)'$/\1/p" workloads/libosmos/install.py)
cosign verify --key ../ucore-strix-halo-ai-docs/cosign.pub "$image"
```

Inspect the installed image without starting it. Run as the serving account in a fresh directory.

```sh
id=$(cat "$HOME/.local/share/ai-box/libosmos/image-id")
container=$(podman create --pull=never --network=none "$id")
podman cp "$container:/usr/share/licenses" ./licenses
podman cp "$container:/usr/share/sources" ./sources
podman rm "$container"
```

Keep both directories with redistributed binaries. [NOTICE](NOTICE) describes library replacement, the Ubuntu source packages, AMD's build recipes and patches, and the license files. Review these against the actual link dependencies whenever changing the SDK or runtime. The inventory records known components and hashes. It cannot establish legal clearance.

The [launcher](../muse/serve_muse.py) uses rootless Podman, an unprivileged UID, dropped capabilities, no new privileges, default seccomp, the ROCm SELinux type, only KFD and the render node, read-only root and model mounts, ephemeral temp space, disabled persistent slots, core dumps and container logs, and zero cgroup swap. The HTTP interface listens only inside llama-swap’s network on loopback. Authenticated Bifrost and llama-swap remain the access boundary. The coordinator and worker share that namespace and can reach each other. Do not publish the private worker API.
