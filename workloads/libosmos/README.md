# libosmos for the four Muse workers

This opt-in serves `muse-glimmer-1.5-30b-worker` from one gfx1151 HIP engine. The [configuration](osmos.json) sets four lanes, 262,144 tokens per request including completion, a shared 1,048,576-token KV pool and Meta’s DFlash-2 drafter. Direct Muse and the three-worker profile continue to use llama.cpp. Clients keep using `local-swarm/nemochonk-muse-swarm` through Bifrost. Only the internal credential needs worker access.

The launcher also sets `--ctx 262144 --kv-tokens 1048576` so the four-worker limit is explicit even with an earlier 0.34.3 image. The [swarm budget and deadlines](../swarm/README.md#how-context-is-shared) depend on the active selector and installed slot count.

## Build and select

Start with the [four-worker swarm](../swarm/README.md#add-muse-glimmer-workers). Run from this checkout as the serving account. Schedule a quiet period, let the worker expire, and leave NemoChonk loaded. For upgrades, update the host Bifrost helper, the swarm CLI and the API adapter as described in the swarm setup. Restarting the gateway interrupts requests. The two Meta downloads need about 17.6 GB plus temporary range files. Keep the existing Unsloth files for direct chat and rollback.

```sh
umask 077
workloads/libosmos/build.sh
python3 -I workloads/libosmos/download_models.py
python3 -I workloads/libosmos/install.py
python3 -I workloads/swarm/benchmark.py --engine muse --workers 4 --tokens 256
python3 -I workloads/swarm/io_report.py
```

[Installation](install.py) verifies both files against [the pinned manifest](assets.json), checks the four-worker catalog and runs the tokenizer check without a network or GPU. It backs up a changed launcher under `~/.local/share/ai-box/libosmos/` and records the immutable local image ID there. On this release the Unsloth target passes the tokenizer check but GPU startup fails on missing RoPE metadata. Test a real request after every update.

To revert, wait for the worker to unload and run `python3 -I workloads/libosmos/install.py --restore`. This removes the selector. The next four-worker request starts llama.cpp. No gateway restart, route edit, Pi model entry or OS image update is required.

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

## Build and distribution boundary

The [workflow](../../.github/workflows/build-libosmos.yml) and local build use the same recipe. The pinned Ubuntu 24.04 ROCm SDK image supplies the compiler. The offline build verifies the [v0.34.3 archive](https://github.com/mrsirg97-rgb/libosmos/releases/tag/v0.34.3) before extraction. The final image starts from scratch with two executables, their dynamic libraries, private-loopback configuration and notices. No upstream installer, downloads at startup, shell, credentials, model files, vision projector or GPU access in CI. CI tests both executables and uploads the notices and a CycloneDX inventory. The build job has read-only repository access. [The initial CI build](https://github.com/ryan-mcd/ucore-strix-halo-ai/actions/runs/50701186955) passed without GPU access. It does not push a registry image.

The [notice bundle](runtime.sh) retains the libosmos, libevt and stb notices, SDK documentation, Ubuntu copyrights, source package versions, common licenses and file hashes. Keep the full bundle with local builds. Review the exact dependency licenses and arrange any required corresponding source before distributing binaries. The generated inventory records file hashes and known components. It is neither an exhaustive license scan nor clearance for redistribution. The operator obtains [Meta's model files](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF/tree/916bf4e6737f6e99751310a7d4c569f21da516aa) separately.

The [launcher](../muse/serve_muse.py) uses rootless Podman, an unprivileged UID, dropped capabilities, no new privileges, default seccomp, the ROCm SELinux type, only KFD and the render node, read-only root and model mounts, ephemeral temp space, disabled persistent slots, core dumps and container logs, and zero cgroup swap. The HTTP interface listens only inside llama-swap’s network on loopback. Authenticated Bifrost and llama-swap remain the access boundary. The coordinator and worker share that namespace and can reach each other. Do not publish the private worker API.
