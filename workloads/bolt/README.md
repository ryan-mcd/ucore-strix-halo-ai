# Resident Home Assistant conversation model

The serving account runs NVIDIA's [Nemotron 3.5 Bolt E4B Q4_K_M](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB/tree/f42033d1f1cbbb6c01610ee05d33644e7a611f49) with the Vulkan llama.cpp server. The model and runtime pins live in [install.py](install.py) and [the Quadlet](ai-box-bolt.container). The service runs outside llama-swap. There is no idle expiry. The server divides 32,768 tokens between two 16,384-token slots, enables conversational mode, disables thinking and reuses prompts in RAM. The GPU runs the decoder. The per-layer token embedding table uses a read-only, CPU memory mapping to leave RAM for NemoChonk. Some model reads can recur under pressure. Tools run in the client.

Run as the prepared serving account from the implementation checkout after booting an image with the assistant provider. Check the GPU memory headroom before installing. The download needs about 6.18 GB plus room for temporary assembly.

```sh
python3 -I workloads/bolt/install.py
python3 -I workloads/bolt/check_gateway.py
python3 -I workloads/bolt/benchmark.py --rounds 3
python3 -I workloads/bolt/benchmark.py --rounds 3 --sessions 2 --stream
```

The installer verifies the model SHA-256, pulls the digest if missing, installs a rootless user Quadlet and adds `"assistant": true` to the existing route. It backs up a prior explicit route under `~/.config/ai-box/backups/`. The first activation restarts Bifrost and interrupts gateway requests. Re-running with an unchanged unit and route checks the assets and starts inactive services. Inspect the state with `systemctl --user status ai-box-bolt.service`.

Configure Home Assistant's **llama.cpp** integration with the Bifrost base URL `http://<tailnet-dns-name>:8081/v1` and the contents of `~/.config/ai-box/bifrost/assistant-client-key`. Select `local-assistant/nemotron-bolt-e4b`, enable Device control for deliberately exposed entities and select the agent in Assist. Transcription and speech synthesis are independent. The backend credential `assistant-key` stays on the appliance. Only the dedicated assistant client key can call Bolt through Bifrost. General and internal swarm credentials cannot access it.

With linger enabled for the serving account, the user Quadlet starts at boot and restarts on exit. Verify `loginctl show-user "$USER" -p Linger` and `systemctl --user list-dependencies default.target`. The model stays loaded across worker swaps. After upgrading an existing shared-key deployment, restart `ai-box-bifrost.service` with the updated gateway helper to apply the new grants.

Use temperature zero (the server default). Include the following behavior in the agent instructions, as in the benchmark.

> If a condition is false, leave the device untouched, call no more tools and explain why.
> Always end with a spoken sentence reporting the device and result, even when no action is needed.

In an initial test without these instructions Bolt requested a fan activation after receiving a temperature below the requested threshold. Enforce important conditions with Home Assistant automations and limit which entities the agent can control.

The synthetic benchmark sends representative tool schemas to Bifrost and validates tool names, targets, argument values and call IDs before simulating results locally. It checks for expected words in final answers. Use `--greedy` to request temperature zero. Real device actions and speech are outside the benchmark.

To test coexistence, run each command on an idle host with both four-worker routes installed. They change the active worker and run the existing delegated review. End with the preferred worker.

```sh
python3 -I workloads/bolt/verify_residency.py --engine qwen4
python3 -I workloads/bolt/verify_residency.py --engine muse
```

To retire the workload, remove the assistant flag from the route (preserve all other grants), restart Bifrost, stop `ai-box-bolt.service`, move its Quadlet out of `~/.config/containers/systemd/` and run `systemctl --user daemon-reload`. On an assistant-only host stop the gateway and retire the route file. Model storage and credentials remain private until separately retired.
