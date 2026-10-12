#!/bin/bash
# Apply the AWDL changes to an installed broadcom-wl-dkms 6.30.223.271 and
# rebuild the module. Only the open wl_linux.c shim changes; the proprietary
# wlc_hybrid.o_shipped is linked as shipped. Run again after broadcom-wl-dkms
# is upgraded (the pacman hook does this).
# Reload afterwards: modprobe -r wl && modprobe wl && systemctl restart wpa_supplicant
# (drops Wi-Fi for ~10-20 s). Revert: restore wl_linux.c.awdl-orig, rebuild.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
src=/usr/src/broadcom-wl-6.30.223.271
sys=$src/src/wl/sys
blob=/usr/lib/broadcom-wl-dkms/wlc_hybrid.o_shipped
stock=352a6e349f74c69b78e7  # sha256 prefix of the 6.30.223.271-49 blob this was tested with
[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
[[ -f $sys/wl_linux.c && -f $blob ]] || { echo "broadcom-wl-dkms 6.30.223.271 is not installed" >&2; exit 1; }
is_stock() { [[ -f $1 && $(sha256sum "$1" | cut -c1-20) == "$stock" ]]; }
# Earlier builds of this backend patched the blob; put a stock copy back.
if ! is_stock "$blob" && is_stock "$blob.awdl-orig"; then
  cp "$blob.awdl-orig" "$blob"; echo "restored the stock blob"
fi
is_stock "$blob" || echo "note: $blob is not the tested 6.30.223.271-49 blob; building anyway" >&2
# A wl_linux.c without our include is pristine (first run, or a package
# upgrade replaced it): keep it as the backup to patch from.
grep -q awdl_blob_syms.h "$sys/wl_linux.c" || cp "$sys/wl_linux.c" "$sys/wl_linux.c.awdl-orig"
cp "$sys/wl_linux.c.awdl-orig" "$sys/wl_linux.c"
patch -d "$src" -p1 < "$here/wl_linux.patch"
"$here/gen-syms-h.sh" "$blob" "$here/blob-syms.txt" > "$sys/awdl_blob_syms.h"
dkms build broadcom-wl/6.30.223.271 --force
dkms install broadcom-wl/6.30.223.271 --force
echo "built; reload wl to use it (see the header of this script)"
