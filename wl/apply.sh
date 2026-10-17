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
# Broadcom blobs this patch was tested with, by full sha256. The patch reads
# and writes the blob's private structures at fixed offsets, so any other blob
# could have the module write to the wrong kernel memory: refuse it.
#   6.30.223.271 as shipped by Arch's broadcom-wl-dkms -49 and -50
tested=(352a6e349f74c69b78e76f68c63752c99b8f6b22dc942af531b754211d7f4743)
[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
[[ -f $sys/wl_linux.c && -f $blob ]] || { echo "broadcom-wl-dkms 6.30.223.271 is not installed" >&2; exit 1; }
is_stock() {
  local sum t
  [[ -f $1 ]] || return 1
  sum=$(sha256sum "$1" | cut -d' ' -f1)
  for t in "${tested[@]}"; do [[ $sum == "$t" ]] && return 0; done
  return 1
}
# Earlier builds of this backend patched the blob; put a stock copy back.
if ! is_stock "$blob" && is_stock "$blob.awdl-orig"; then
  cp "$blob.awdl-orig" "$blob"; echo "restored the stock blob"
fi
if ! is_stock "$blob"; then
  echo "refusing: $blob (sha256 $(sha256sum "$blob" | cut -d' ' -f1)) is not a Broadcom blob this patch was tested with." >&2
  echo "The stock wl driver stays as it is, so Wi-Fi keeps working; AirDrop needs a release of omdrop-bcm4360 tested with this blob." >&2
  exit 1
fi
# A wl_linux.c without our include is pristine (first run, or a package
# upgrade replaced it): keep it as the backup to patch from.
grep -q awdl_blob_syms.h "$sys/wl_linux.c" || cp "$sys/wl_linux.c" "$sys/wl_linux.c.awdl-orig"
cp "$sys/wl_linux.c.awdl-orig" "$sys/wl_linux.c"
patch -d "$src" -p1 < "$here/wl_linux.patch"
"$here/gen-syms-h.sh" "$blob" "$here/blob-syms.txt" > "$sys/awdl_blob_syms.h"
dkms build broadcom-wl/6.30.223.271 --force
dkms install broadcom-wl/6.30.223.271 --force
echo "built; reload wl to use it (see the header of this script)"
