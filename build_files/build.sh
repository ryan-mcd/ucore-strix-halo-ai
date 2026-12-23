#!/bin/bash
set -euo pipefail

# Follow Bluefin's Fedora desktop hardware model: ship drivers, firmware and
# network backends in the image, rather than downloading them on first boot.
# Fedora owns the vendor selection in @hardware-support and linux-firmware's
# recommendations. Explicitly install the recommendations even when the base
# already contains linux-firmware with its weak dependencies omitted.
packages=(
    @hardware-support linux-firmware alsa-firmware alsa-sof-firmware
    NetworkManager-wifi NetworkManager-bluetooth NetworkManager-wwan
    wpa_supplicant iwd bluez ModemManager fwupd pciutils usbutils
    mesa-dri-drivers mesa-vulkan-drivers mesa-va-drivers libva-utils vulkan-tools
    alsa-utils alsa-ucm pipewire pipewire-alsa pipewire-pulseaudio wireplumber
    nvme-cli smartmontools lm_sensors bolt
    python3 toolbox bubblewrap crun passt openssh-clients policycoreutils-python-utils util-linux
    container-selinux firewalld nftables just
)
dnf5 install -y "${packages[@]}"
mapfile -t firmware_packages < <(rpm -q --recommends linux-firmware)
if ((${#firmware_packages[@]} == 0)); then
    echo 'linux-firmware has no vendor recommendations; review the Fedora hardware profile.' >&2
    exit 1
fi
dnf5 install -y "${firmware_packages[@]}"
dnf5 clean all
# Repository counters, DNF locks and package policy-install scratch data are
# builder state; the installed SELinux policy remains under /etc/selinux.
rm -rf /var/lib/dnf/repos /run/dnf /run/selinux-policy

# Only host support belongs here; ROCm/PyTorch stay in runtime containers.
python3 /ctx/hardware/check.py
cp -avf /ctx/system_files/. /
# Compile the confined ROCm domain without reloading the builder's policy.
semodule -s targeted -n -i /usr/share/udica/templates/base_container.cil \
    /usr/share/ai-box/strix_rocm.cil
systemctl enable ai-box-strix-rocm-policy.service
chmod 0755 /usr/bin/ai-box /usr/bin/ai-box-provision /usr/bin/ai-box-bifrost /usr/bin/ujust
chmod 0755 /usr/bin/ai-box-llama-swap
chmod 0755 /usr/libexec/ai-box-strix-rocm-policy
command -v tailscale
test -f /usr/lib/systemd/system/tailscaled.service
ujust --list
ujust tailscale
python3 /ctx/network/check.py
systemctl enable ai-box-api-firewall.service
systemctl --global enable ai-box-bifrost.service
python3 /ctx/bifrost/check.py
# Parse the rootless router Quadlet without pulling images or running nested Podman.
env -u QUADLET_UNIT_DIRS \
    /usr/lib/systemd/user-generators/podman-user-generator --user --dryrun \
    | grep -Fx -- '---ai-box-llama-swap.service---'
# Use synthetic credentials/provider in the isolated builder, then stop the fixture.
python3 /ctx/bifrost/check_live.py
# Provision only when the serving-account file is configured.
systemctl enable ai-box-provision.service
python3 /ctx/provision/check.py
# Apply the text-console display policy at boot on both rpm-ostree and bootc hosts.
systemctl enable ai-box-console-awake.service
python3 /ctx/console/check.py

# Enabling the vendor unit can generate transient SELinux label-install state.
rm -rf /run/selinux-policy
rm -f /run/systemd/systemd-units-load
if [[ -d /run/systemd ]]; then
    rmdir --ignore-fail-on-non-empty /run/systemd
fi
# Do not expose a rootful Podman API socket or leave fixture services running.
