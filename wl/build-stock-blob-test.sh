#!/bin/bash
# Build wl.ko out of tree, as apply.sh would, without installing anything.
# Links the stock blob, as apply.sh does. Nothing under /usr/src or /usr/lib
# changes.
# usage: build-stock-blob-test.sh OUTDIR  -> OUTDIR/src/wl.ko
# Load it with tools/wl-swap.sh test OUTDIR/src/wl.ko
set -euo pipefail
out=$1
here=$(cd "$(dirname "$0")" && pwd)
pkg=/usr/src/broadcom-wl-6.30.223.271
stock=$out/wlc_hybrid.o_shipped.stock
# the stock blob: the installed one, else a backup an earlier build left
for b in /usr/lib/broadcom-wl-dkms/wlc_hybrid.o_shipped{,.awdl-orig}; do
  [[ -f $b && $(sha256sum "$b" | cut -c1-20) == 352a6e349f74c69b78e7 ]] && { blob=$b; break; }
done
[[ -n ${blob:-} ]] || { echo "no stock 6.30.223.271-49 blob found" >&2; exit 1; }
rm -rf "$out/src"; mkdir -p "$out"; cp -a "$pkg" "$out/src"; cp "$blob" "$stock"
sys=$out/src/src/wl/sys
# pristine wl_linux.c (apply.sh's backup if it already patched it), then the AWDL patch
if grep -q awdl_blob_syms.h "$sys/wl_linux.c"; then cp "$sys/wl_linux.c.awdl-orig" "$sys/wl_linux.c"; fi
patch -s -d "$out/src" -p1 < "$here/wl_linux.patch"
"$here/gen-syms-h.sh" "$stock" "$here/blob-syms.txt" > "$sys/awdl_blob_syms.h"
sed -i "s|^ldflags-y .*|ldflags-y := $stock|" "$out/src/Makefile"
make -C "/lib/modules/$(uname -r)/build" M="$out/src" -j"$(nproc)" >"$out/build.log" 2>&1 \
  || { tail -20 "$out/build.log"; exit 1; }
echo "built $out/src/wl.ko ($(modinfo -F srcversion "$out/src/wl.ko")) against $(basename "$blob")"
