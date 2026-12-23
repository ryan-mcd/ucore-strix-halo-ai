# NemoChonk Nano on Strix Halo

**Offline compatibility testing only.** Use [Gufo](../gufo/README.md#nemochonk-coordinator) for serving.

The probe reads the [shared Gufo profile](../gufo/profiles/nemochonk-nano-95b-a7b-preview.json) and stages the two Unsloth `UD-Q4_K_XL` target shards. It skips the MTP head. Use the Gufo downloader for a complete serving installation.

## Reproduce the check

Use the [serving account prerequisites](../gufo/README.md#prepare-the-account). Keep `workloads/gufo` next to `workloads/vllm` for the shared manifest checks and resumable downloader. Run in the serving account’s user session from the checkout, with the GPU idle. Allow 117 GB for weights and temporary assembly, plus storage for the image.

```sh
umask 077
python3 -I workloads/vllm/nemochonk.py stage
podman pull docker.io/kyuz0/vllm-therock-gfx1151@sha256:52632356c12c5386a1511fc4b02f17974c9b030c62abf0571583d3edb6adc8c7
systemd-run --user --pipe --wait --collect -p LimitMEMLOCK=infinity \
    /usr/bin/python3 -I "$PWD/workloads/vllm/nemochonk.py" probe
```

The 53,382,844,864 bytes live under `/var/models/llm/nemochonk-nano-95b-a7b-preview/UD-Q4_K_XL/`. The probe rechecks size and SHA-256 for both files, presents the model directory read-only to rootless Podman and selects the first shard. It requests one sequence at the native 1,048,576-token context with a 116 GiB memory cap. Networking is disabled. No service or credentials are installed.

## Observed on 2026-12-19

The earlier probe used UD-Q8_K_XL. The Q4 probe has not been run. vLLM 0.35.0+strix recognized `gfx1151`. The image lacks the [GGUF plugin](https://docs.vllm.ai/en/latest/features/quantization/gguf/). It rejected the local GGUF path. A separate offline build of plugin 0.0.5 for ROCm reached its parser, which required an identifiable model configuration. Transformers 5.25.1 with gguf 0.19.0 explicitly rejected the `nemochonk` architecture. The vLLM registry lacked Mistral 5 and NemoChonk. The [upstream vLLM recipe](https://recipes.vllm.ai/mistralai/NemoChonk-Nano-95B-A7B-Preview) describes native Mistral MXFP4 on CUDA.

The probe exits nonzero on failure. See the [hardware evaluation](../../../ucore-strix-halo-ai-docs/knowledge/runtimes/vllm.md) for the separate llama.cpp control. No vLLM throughput or session limit was measured.
