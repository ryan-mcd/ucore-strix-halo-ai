#!/bin/bash
set -euo pipefail
root=/rootfs
licenses=$root/usr/share/licenses
mkdir -p "$root"/{bin,etc,lib,lib64,tmp,models} "$licenses"
chmod 1777 "$root/tmp"
install -m 0755 bin/osmos-api bin/osmos-serve "$root/bin/"
install -m 0644 osmos.json "$root/etc/"
install -m 0644 NOTICE LICENSE "$licenses/"
install -m 0644 third_party/libevt/LICENSE "$licenses/libevt"
sed -n '/ALTERNATIVE A - MIT License/,/ALTERNATIVE B/{ /ALTERNATIVE B/!p; }' third_party/stb/stb_image.h >"$licenses/stb"
grep -q 'Sean Barrett' "$licenses/stb"
mkdir "$licenses/ROCm"
cp -rL "$ROCM_DEVEL_PATH/share/doc/"{NOTICES.txt,amd_comgr,hip,rocr,rocprofiler-register} "$licenses/ROCm/"
cp "$ROCM_DEVEL_PATH/share/therock/therock_manifest.json" "$licenses/ROCm/"
test -s "$licenses/ROCm/NOTICES.txt"
cp -rL /usr/share/common-licenses "$licenses/"
for pkg in libc6 libstdc++6 libgcc-s1; do
    cp "/usr/share/doc/$pkg/copyright" "$licenses/$pkg"
    dpkg-query -W -f='${Package} ${Version} ${source:Package} ${source:Version}\n' "$pkg" >> "$licenses/ubuntu-packages"
done
# Copy only the dynamic link closure. Reject unexpected SDK or system paths.
export LD_LIBRARY_PATH="$ROCM_DEVEL_PATH/lib:$LD_LIBRARY_PATH"
ldd bin/osmos-api bin/osmos-serve > /tmp/deps
if grep -q 'not found' /tmp/deps; then cat /tmp/deps; exit 1; fi
while read -r lib; do
    case "$lib" in
        "$ROCM_DEVEL_PATH"/lib/*|/lib/x86_64-linux-gnu/*|/usr/lib/x86_64-linux-gnu/*)
            cp -L "$lib" "$root/lib/" ;;
        *) echo "Unexpected dependency $lib"; exit 1 ;;
    esac
done < <(awk '/=> \// {print $3}' /tmp/deps | sort -u)
cp -L /lib64/ld-linux-x86-64.so.2 "$root/lib64/"
python3 -I sources.py install
cd "$root"
sha256sum bin/* lib/* lib64/* etc/osmos.json > "$licenses/SHA256SUMS"
python3 -I /src/inventory.py "$licenses" > "$licenses/sbom.cdx.json"
