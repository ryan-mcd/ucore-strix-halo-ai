# Cohere Transcribe 2 Nano on the Strix Halo NPU

One [rootless Quadlet](ai-box-speech.container) runs a custom Ubuntu 24.04 image with [FastFlowLM 1.0.16](https://github.com/ROCm/FastFlowLM/releases/tag/v1.0.16), the XRT runtime and the [authenticated API](server.py). The [Cohere Nano ASR model](https://fastflowlm.com/docs/models/cohere-transcribe2/) stays on the AMD XDNA NPU independently of llama-swap.

The [speech workflow](../../.github/workflows/build-cohere-npu.yml) builds the [Containerfile](Containerfile) separately from uCore. The publication target is `ghcr.io/ryan-mcd/ucore-strix-halo-ai-cohere-npu`. The serving account pulls the result. Model weights and credentials stay on the serving host.

Home Assistant, desktop applications and scripts all use the same Bifrost endpoint. The speech service needs no additional LAN listener or forwarding rule.

```text
Clients → Bifrost :8081/v1/audio/transcriptions
        → authenticated loopback backend :9070
        → FastFlowLM on private loopback :52625 → NPU
```

| Credential under `~/.config/ai-box/bifrost/` | Use |
| --- | --- |
| `speech-client-key` | Give this Bifrost key to transcription clients. It grants access only to `local-stt/cohere-transcribe-2-nano`. |
| `client-key` | Existing general key with access to configured providers including speech. |
| `speech-key` | Keep this private backend credential on the host. Only Bifrost and the container need it. |

The serving account owns the workload. The uCore image supplies the AMD driver and firmware prerequisites, NPU device policy, storage helper and optional gateway provider. It does not install the container or download the model during the OS build.

## Prepare the host

Boot the updated uCore image with enforcing SELinux and IOMMU enabled. Use the repository checkout on the host. Configure the dedicated serving account first. As administrator, from the checkout root, prepare persistent storage and set the memory-lock ceiling for that account's systemd user manager. Replace `YOUR_SERVICE` with the account name. Skip account commissioning if already configured.

```sh
sudo ai-box-provision --serving YOUR_SERVICE
sudo ai-box-provision --model-storage
serving_uid=$(id -u YOUR_SERVICE)
sudo install -D -m 0644 workloads/cohere-npu/90-ai-box-npu.conf \
  "/etc/systemd/system/user@${serving_uid}.service.d/90-ai-box-npu.conf"
sudo systemctl daemon-reload
```

Apply the drop-in on the next host reboot, or restart that user manager during a maintenance window. Restarting a user manager interrupts the account's other services. The drop-in allows a 4 GiB hard memlock limit for that account. The speech service requests that limit. The combined container has a 4 GiB memory cap. The user service also disables swap for the container monitor and sets a zero core size limit. Allow for shared system memory when sizing concurrent LLM workloads. These limits need target qualification.

The supported path needs a working `amdxdna` driver, firmware and `/dev/accel/accel0`. The host sets render-group access to the AMD accelerator and labels it as a DRM device. `ai-box doctor` reports NPU access. Check the [upstream Linux requirements](https://fastflowlm.com/docs/install_lin/) if the device is missing. XRT userspace runs in the container. Avoid host DKMS installation and broad device access.

## Install as the serving account

Ensure the serving user can read the published GHCR package. For private packages, authenticate Podman to `ghcr.io` as that user. Run from the checkout root in the serving account's systemd session. Back up any existing Bifrost route. The speech installer reserves `local-stt` and loopback port 9070.

```sh
python3 -I workloads/cohere-npu/install.py
```

The installer pulls `:latest` once, resolves its manifest digest and writes the immutable `Image=...@sha256:...` reference into `~/.config/containers/systemd/ai-box-speech.container`. To select a particular release, use the digest from the GitHub Actions publication summary instead. Set `SPEECH_DIGEST` to the `sha256:...` portion.

```sh
python3 -I workloads/cohere-npu/install.py --digest "$SPEECH_DIGEST"
```

The same digest runs `flm pull cohere-transcribe2:nano` with a writable mount at `/var/models/stt/cohere-transcribe-2-nano` and no NPU or credentials. The serving Quadlet mounts the weights and backend key read-only, starts `ai-box-speech.service` and uses the existing image on subsequent starts. The Quadlet waits for the HTTP adapter to reject an unauthenticated discovery request with HTTP 401 before reporting startup complete. The adapter binds only after the FastFlowLM listener opens. A published Podman port alone can precede model startup. The installer restarts Bifrost once to apply the route. Linger and `WantedBy=default.target` support startup at boot. Check the deployed pin with `grep '^Image=' ~/.config/containers/systemd/ai-box-speech.container`. The installer verifies digest selection. Consumer signature enforcement and model provenance remain operator responsibilities.

For an upgrade, stop `ai-box-speech.service`. Move the old Quadlet outside the generator directory. When migrating from the two-container setup, also stop and retire `ai-box-speech-api.service` and its `.container` file. Run `systemctl --user daemon-reload` and rerun the installer. It refuses to overwrite previous units. The old `~/.local/share/ai-box/speech/` runtime can be retained for rollback. Keep weights and credentials in place.

The installer preserves existing configured chat providers, imports only the port from a legacy route and adds `"speech": true` to `~/.config/ai-box/bifrost-backend.json`. With no existing route it writes `{"speech":true}`. Keep this model out of `~/.config/ai-box/llama-swap/config.json`. Gateway and speech service restarts are independent. See the [combined and speech-only examples](../../examples/README.md).

## Transcribe a recording

Set `BIFROST_URL` to `http://BOX_TAILSCALE_IP:8081/v1` and `BIFROST_KEY_FILE` to a private file containing the speech client key. Distribute credentials through a trusted secret channel. The command reads the header from stdin to keep the key out of curl's command-line arguments. The accepted direct LAN HTTP path sends both credentials and audio in cleartext. Prefer the tailnet.

```sh
printf 'Authorization: Bearer %s\n' "$(cat "$BIFROST_KEY_FILE")" | \
  curl --fail-with-body --silent --show-error -H @- \
    -F model=local-stt/cohere-transcribe-2-nano \
    -F language=en -F response_format=json -F file=@recording.wav \
    "$BIFROST_URL/audio/transcriptions"
```

Omit `language` to request automatic language detection. The adapter supports JSON, plain text, verbose JSON, SRT, VTT and transcription streaming. Begin with JSON for Bifrost. Gateway translation of richer formats and streaming needs target verification. Bifrost limits the entire request to 8 MiB including multipart overhead. Split larger recordings at pauses. The local adapter enforces an 8 MiB upload limit. Requests share a single resident model and run one at a time. A long recording can delay a voice command.

Keep `~/.config/ai-box/bifrost/speech-key` private to the serving account. Bifrost uses this distinct credential to reach the adapter. The container publishes only its authenticated API on host loopback. The FastFlowLM listener stays inside the private container network. After replacing the speech key, restart `ai-box-speech.service` and Bifrost so the file mount and gateway environment agree.

## Home Assistant

Use the [OpenAI Compatible custom integration](https://github.com/adamjs83/ha-openai-compatible) to connect directly to Bifrost. This is third-party code installed on Home Assistant. Review the release before installing. The uCore installer does not change Home Assistant.

1. Install OpenAI Compatible following its Marketplace or manual instructions and restart Home Assistant if requested.
2. Add the integration under Settings → Devices & services. Use `http://BOX_TAILSCALE_IP:8081/v1` as its base URL and the contents of `speech-client-key` as its API key.
3. Add a speech-to-text service. Select `local-stt/cohere-transcribe-2-nano`. Leave prompting at the default. The adapter accepts an optional prompt hint of up to 4096 bytes and discards it because Nano's FastFlowLM interface does not support prompting.
4. Select this speech-to-text entity in Settings → Voice assistants. Keep your existing wake word, conversation agent and speech synthesis selections.

The [custom integration](https://github.com/adamjs83/ha-openai-compatible/blob/main/custom_components/openai_compatible/stt.py) sends an OpenAI-style multipart upload with the model ID, a WAV recording, language and JSON response format. The [built-in LiteLLM integration in Home Assistant 2026.12](https://github.com/home-assistant/core/blob/2026.12.0/homeassistant/components/litellm/config_flow.py#L108-L121) also asks for `/v1/model/info`. The tested Bifrost binary returned HTTP 200 with HTML there. Home Assistant expects a JSON object and its fallback only handles API errors. Use the custom integration for this gateway version.

## CI and local image check

The speech workflow runs for relevant pull requests, matching pushes to `main`, weekly refreshes and manual dispatch. The Linux AMD64 build checks the FastFlowLM archive SHA-256 and includes the upstream licenses in `/opt/flm`. The [image check](check_image.py) runs offline, checks the Nano catalog and linked libraries, and sends a synthetic WAV through the actual adapter to a test endpoint. It needs no NPU, secrets or model files. To repeat it from the checkout root, run the following on an AMD64 Podman builder.

```sh
podman build --format oci --tag localhost/cohere-npu:test workloads/cohere-npu
podman run --rm -i --network=none --read-only --cap-drop=all \
  --security-opt=no-new-privileges --entrypoint=/usr/bin/python3 \
  localhost/cohere-npu:test -IB - < workloads/cohere-npu/check_image.py
```

Trusted default-branch runs pass the archive to the [shared publisher](../../.github/workflows/publish.yml) on a fresh runner. It signs and verifies the digest with the repository's Cosign configuration before promoting `latest`, `latest-YYYYMMDD` and `sha-<commit>`. The workflow requires the existing `SIGNING_SECRET` and package write permission for publication. Pull requests build and test without signing credentials.

## Optional gateway check

From the checkout root on Linux with the image's Bifrost executable installed, run `python3 workloads/cohere-npu/check_gateway.py` in a development environment containing `aiohttp` and the OpenAI Python SDK. The fixture sends a synthetic WAV to Bifrost and the actual HTTP adapter using temporary credentials. It substitutes a test endpoint for FastFlowLM and checks discovery, speech-only authorization and transcription in speech-only and mixed configurations. It does not require model weights or Home Assistant.

## Disable or roll back

Stop `ai-box-speech.service`, move `ai-box-speech.container` out of `~/.config/containers/systemd/` and run `systemctl --user daemon-reload`. Restore the saved Bifrost route and restart the gateway. On a speech-only host with no other route, remove the explicit route and stop the gateway. Keep credentials and weights private for recovery.
