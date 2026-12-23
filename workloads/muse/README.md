# Muse Glimmer 1.5 30B on Strix Halo

For shared 256K and standalone 1M image input, use the [libosmos setup](../libosmos/README.md). The instructions below cover the original Vulkan setup.

Use `local-chat/muse-glimmer-1.5-30b` at Bifrost’s authenticated `/v1/chat/completions` endpoint. This text-only profile uses [Unsloth UD-Q4_K_XL](https://huggingface.co/unsloth/Muse-Glimmer-1.5-30B-GGUF/tree/ed6648bec6218743a833b54606b4ab8a6fce0d87) with llama.cpp Vulkan. The appliance’s Strata loader rejected the GGUF architecture. [Upstream Strata support](https://github.com/Niko1221/Strata/issues/10281) is pending as of the December 20 test.

## Install as the serving account

Follow the [account prerequisites](../gufo/README.md#prepare-the-account). Use the host helpers supporting private router networking and an explicit provider configuration. Run from this checkout with the shared [chat installer](../chat_install.py) and [downloader](../gufo/download.py) present. Allow 34 GB for both models and temporary ranges, plus the container image.

```sh
umask 077
python3 -I workloads/muse/install.py --download --activate
```

[Installation](install.py) verifies the 15,686,273,120-byte target and 1,883,987,232-byte Q4_K_M drafter by SHA-256 under `/var/models/llm/muse-glimmer-1.5-30b` and requires the pinned image. Omit `--download` to use existing artifacts. The installer backs up affected files under `~/.config/ai-box/backups/` and validates the merged catalog. Activation interrupts requests and restarts llama-swap and Bifrost. Omit `--activate` to stage the files until maintenance.

The [launcher](serve_muse.py) runs on private loopback in llama-swap’s network namespace. Only the render device and the read-only model directory are passed through. Direct Muse starts on demand and expires after 900 idle seconds by default. The Muse swarm worker has no idle expiry. In this original llama.cpp configuration, selecting direct Muse unloads the active swarm pair. [Shared direct requests](../swarm/README.md#direct-requests-to-shared-workers) move the default to the 256K libosmos worker and keep 1M libosmos under the explicit suffix. Switching back unloads direct Muse. The [optional Muse swarm](../swarm/README.md#add-muse-glimmer-workers) starts the same launcher with `--worker-slots 4` for four independent 65,536-token contexts alongside NemoChonk. By default both profiles share the model files and DFlash-2 settings. The [optional libosmos worker](../libosmos/README.md) uses separate Meta weights and four 262,144-token contexts.

The seven independent slots each have 1,048,576 tokens shared by prompt and output. Short requests can run concurrently. The gateway caps requests at 8 MiB. The local-chat timeout is 600 seconds by default and 7,200 seconds when the Muse worker alias is configured. The model can spend its output budget on reasoning before returning visible text. Start with `reasoning_effort` set to `low` and allow enough output tokens. This profile serves text only.

The launcher enables [DFlash-2](https://unsloth.ai/docs/models/muse-glimmer) for all seven slots. The GPU drafts up to three tokens per step with the matching Muse 1.5 drafter and the target verifies the proposals. No extra request field or client model ID is needed.

## Repeat the streaming test

```sh
for clients in 1 2 4 7 8; do
  python3 -I workloads/gufo/benchmark_sessions.py --provider local-chat \
    --model muse-glimmer-1.5-30b --requests "$clients" --tokens 256 --reasoning-effort low
done
```

Check `peak_overlapping_streams` and each request’s first-token time to distinguish queueing from parallel generation. See the [measured results](../../../ucore-strix-halo-ai-docs/knowledge/runtimes/muse-glimmer.md).
