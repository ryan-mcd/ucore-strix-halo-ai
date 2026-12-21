# NemoChonk Nano through Strata and llama-swap

Use `local-chat/nemochonk-nano-95b-a7b-preview` at Bifrost's `/v1/chat/completions` endpoint on port 8081. This text-only profile supports streaming. The [launcher](serve_strata.py) uses the standalone HIP engine, BF16 KV, the native 1,048,576-token window and adaptive multi-token prediction with a maximum draft depth of three. The prompt and output share that window.

## Install as the serving account

Follow the [host and account prerequisites](../gufo/README.md#prepare-the-account). Use the image helpers supporting `"network": "router"`. Keep `workloads/chat_install.py` and `workloads/gufo` beside `workloads/strata` for route installation, downloads and benchmarks. Run in the account's user session from the checkout. Allow 124 GB for weights and temporary files plus space for the ROCm image and build.

```sh
umask 077
python3 -I workloads/strata/build.py
python3 -I workloads/strata/install.py --download --activate
```

The [Containerfile](Containerfile) checks the pinned Strata archive hash and compiles the GGUF server for gfx1151 without build networking. The Ubuntu base supplies the ROCm SDK and runtime libraries. The build skips CUDA-only pack targets. To reuse a downloaded GitHub tarball, pass `--archive PATH` to the build script. The installer records the local image ID so changing a tag does not change the running engine. Reinstall after rebuilding.

The [installer](install.py) verifies both Unsloth `UD-Q8_K_XL` shards and the Q8_0 MTP head under `/var/models/llm/nemochonk-nano-95b-a7b-preview` by size and SHA-256. The three files total 61.56 GB. The main shards contain mixed MXFP4, BF16 and F32 tensors. Only the draft head uses Q8_0. Omit `--download` to require existing files.

The installer backs up affected files under `~/.config/ai-box/backups/`, installs the launcher and merges the model into the llama-swap catalog and Bifrost's `local-chat` provider. It preserves the Gufo routes. Migrate a legacy single backend to [explicit providers](../../examples/README.md) first. Activation interrupts active requests and restarts the router and gateway once. Omit `--activate` to stage the files, then reload the user manager and restart the two services during maintenance.

On demand, the companion starts one rootless container on private loopback inside the router's network namespace. It gets the GPU and its read-only model directory. No engine port is published. The engine stops on a model switch or after 900 idle seconds by default. The 116 GiB container cap does not reserve memory. The [optional Qwen4 swarm](../swarm/README.md) disables Strata idle expiry and allows both engines to run together.

## Measure concurrent requests

```sh
for clients in 1 2 3; do
  python3 -I workloads/gufo/benchmark_sessions.py --provider local-chat \
    --model nemochonk-nano-95b-a7b-preview --requests "$clients" --tokens 512
done
```

The [HTTP server](https://github.com/Niko1221/Strata/blob/1503ce9f3b2b175c7b1feb74c1f2dd5cf58656e2/engine/src/nemochonk/nc_http_server.hpp#L714-L725) generates one response at a time. Inspect `peak_overlapping_streams`, time to first token and end-to-end throughput to see queueing. On the Radeon 8060S the native-window one-client run decoded at 26.14 tokens/s. Three clients completed in 59.05 seconds with one active stream. The server used 68.36 GiB of GTT. See the [measurements](../../../ucore-strix-halo-ai-docs/knowledge/runtimes/strata.md).

## Test long conversations

Run this separately on an idle server. Allow several hours for the native-window test. The gateway limits requests to 8 MiB and sets a 600-second upstream timeout by default. When the Muse worker alias is configured, local-chat has a 7,200-second timeout. Strata processes the input before sending the first streaming event. A single long uncached prompt can exceed the timeout even when its token count fits.

```sh
python3 -I workloads/strata/benchmark_context.py
```

The probe builds a synthetic conversation in successive turns, checks the cached prefix and adapts the next turn size to the measured time. It then requests recall of a code from the first turn with 64 tokens reserved, followed by a separate 512-token streaming generation sharing the history. Timing for the final turn excludes building that history. Use `--context 32768` for a shorter test without changing the server setting. Avoid competing requests and model switches during this run.

On the Radeon 8060S the probe built 1,044,480 tokens of history in 2 h 28 min. Recall passed at 1,048,512 input tokens. A separate 1,048,064-token input generated the full 512 tokens at 13.32 tokens/s with 54.35 seconds to first text. See the [per-turn results](../../../ucore-strix-halo-ai-docs/knowledge/runtimes/strata-native-capacity.json).
