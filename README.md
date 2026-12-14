# Strix Halo AI box

Headless uCore image for the Framework Desktop and operator-managed containers. The platform is a development candidate; production trust, build isolation, network policy and hardware qualification remain incomplete.

The canonical guides, OKF second brain, and security evaluation have moved to the sibling documentation checkout:

- [Documentation and deployment guide](../ucore-strix-halo-ai-docs/README.md)
- [Knowledge entry point](../ucore-strix-halo-ai-docs/knowledge/index.md)
- [Security assessment](../ucore-strix-halo-ai-docs/knowledge/security/assessment.md)
- [Detailed findings and remediation](../ucore-strix-halo-ai-docs/knowledge/security/findings.md)

These links expect the two directories side by side. The documentation destination has not been published to a remote repository by this task.

## Implementation

`Containerfile` and `build_files/build.sh` define the host. Podman and Quadlet are available for containers you deploy. The image ships Bifrost and host provisioning. Inference engines, models, and their service definitions are operator-managed.

The compatibility target is the whole Framework Desktop, using working Bluefin as the reference. The image includes Fedora hardware support/firmware, network backends, Mesa graphics/video, ALSA/PipeWire audio, storage diagnostics and USB4 authorization tooling. Build checks cover graphics, NPU, networking, Bluetooth, audio, NVMe, USB/USB4, input, thermal monitoring and TPM module availability on x86_64. Boot, display/audio outputs, expansion cards, power management and firmware updates still require actual platform acceptance. See [hardware support and installation](../ucore-strix-halo-ai-docs/knowledge/hardware/support.md). These additions apply to the built appliance image; an already downloaded stock Fedora CoreOS live ISO is a separate environment and does not acquire them.

## Prepare a serving account

Create a dedicated unprivileged account, then run `sudo ai-box-provision --serving YOUR_SERVICE`. The helper grants AMD render access, allocates subordinate IDs, enables linger, and checks rootless Podman. `sudo ai-box-provision --check` verifies access. Run `ai-box doctor` as the serving account to see host diagnostics. A fresh host can supply the account and `/etc/ai-box/serving-account` through [Butane](../ucore-strix-halo-ai-docs/knowledge/operations/provisioning.md).

## Route to an existing backend

As the serving account, configure `~/.config/ai-box/bifrost-backend.json` with the backend port, for example `{"port":8080}`. Configure your authenticated OpenAI-compatible engine to publish on `127.0.0.1` at that port and give it the same private backend key stored in `~/.config/ai-box/api-key`. Start or refresh Bifrost with `systemctl --user restart ai-box-bifrost.service` after setting up the route and key. The [Bifrost guide](../ucore-strix-halo-ai-docs/knowledge/operations/bifrost.md) covers credentials, client access and verification.

Bifrost serves IPv4 port `8081` behind the image's nftables guard and firewalld policy. Clients use its separate private client key. The gateway reuses existing credentials and can read the port from a legacy `~/.config/ai-box/config.json`. On a fresh host with no route file, the gateway skips startup.

Run `ujust` on the host to list image-provided operator recipes. `ujust tailscale enable` starts Tailscale and enables it at boot. Run `sudo tailscale up` to enroll the host in your tailnet. See the [Tailscale setup guide](../ucore-strix-halo-ai-docs/knowledge/operations/deploy.md#enable-tailscale).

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

Documentation validation runs in the documentation project using its `requirements-dev.txt`. To explicitly validate both checkouts with an interpreter that has those dependencies, run `python3 scripts/validate.py --docs ../ucore-strix-halo-ai-docs`.

## Build

On a Linux builder with Podman and Just, run `just build`. CI validates the workflows, shell, configuration and tests, then builds an OCI image with Buildah on native AMD64. A fresh job copies, signs and verifies the candidate before updating release tags; it does not execute the candidate image. Publishing requires `SIGNING_SECRET` on the default branch. Pull requests, including Dependabot PRs, build without publishing or signing secrets.

Dependabot checks GitHub Actions, the `ucore-minimal:stable` base reference, and the Bifrost image digest in `Containerfile`. Bifrost's `build_files/bifrost/source.json` preserves the original reviewed release baseline separately from the current build pin. Image builds check host hardware support, the provisioning unit, Podman networking, and the actual Bifrost binary against a synthetic authenticated backend. See [CI and dependency maintenance](../ucore-strix-halo-ai-docs/knowledge/operations/ci.md) for the release flow and validation limits.
