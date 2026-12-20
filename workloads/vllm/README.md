# NemoChonk Nano on Strix Halo

**Staging and offline compatibility testing only.** The pinned vLLM image fails before generation. Use [Strata](../strata/README.md) to serve the same shards and the additional MTP head through llama-swap.

The [profile](nemochonk-nano-95b-a7b-preview.json) pins both [Unsloth UD-Q8_K_XL shards](https://huggingface.co/unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF/tree/25d0e9572ce7fec24a70273d1b1e745f5f052290/UD-Q8_K_XL). The release name is misleading. The 1,048 tensors are 56 MXFP4 expert tensors, 394 BF16 tensors and 598 F32 tensors. None are Q8. The separate Q8_0 MTP file is a drafter. This text test skips the drafter and vision projector.

## Reproduce the check

Use the [serving account prerequisites](../gufo/README.md#prepare-the-account). Keep `workloads/gufo` next to `workloads/vllm` for the shared manifest checks and resumable downloader. Run in the serving account’s user session from the checkout, with the GPU idle. Allow 117 GB for weights and temporary assembly, plus storage for the image.

```sh
umask 077
python3 -I workloads/vllm/nemochonk.py stage
podman pull docker.io/kyuz0/vllm-therock-gfx1151@sha256:52632356c12c5386a1511fc4b02f17974c9b030c62abf0571583d3edb6adc8c7
systemd-run --user --pipe --wait --collect -p LimitMEMLOCK=infinity \
    /usr/bin/python3 -I "$PWD/workloads/vllm/nemochonk.py" probe
```

The 58,024,759,744 bytes live under `/var/models/llm/nemochonk-nano-95b-a7b-preview/UD-Q8_K_XL/`. The probe rechecks size and SHA-256 for both files, presents the model directory read-only to rootless Podman and selects the first shard. It requests one sequence at the native 1,048,576-token context with a 116 GiB memory cap. Networking is disabled. No service or credentials are installed.

## Observed on 2026-12-19

vLLM 0.35.0+strix recognized `gfx1151`. The image lacks the [GGUF plugin](https://docs.vllm.ai/en/latest/features/quantization/gguf/). It rejected the local GGUF path. A separate offline build of plugin 0.0.5 for ROCm reached its parser, which required an identifiable model configuration. Transformers 5.25.1 with gguf 0.19.0 explicitly rejected the `nemochonk` architecture. The vLLM registry lacked Mistral 5 and NemoChonk. The [upstream vLLM recipe](https://recipes.vllm.ai/mistralai/NemoChonk-Nano-95B-A7B-Preview) describes native Mistral MXFP4 on CUDA.

The probe exits nonzero on failure. See the [hardware evaluation](../../../ucore-strix-halo-ai-docs/knowledge/runtimes/vllm.md) for the separate llama.cpp control. No vLLM throughput or session limit was measured.
