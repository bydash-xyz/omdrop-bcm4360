#!/bin/bash
# usage: tools/release-pkgbuild.sh vX.Y.Z OUTDIR
#
# Writes a PKGBUILD (plus the .install file it names) that builds a published
# tag from GitHub's tarball of it, pinned by sha256, instead of from a
# checkout. Attach both to the GitHub release: `makepkg -si` beside them then
# verifies what it installs. The PKGBUILD in the repository can't carry that
# checksum itself, since the tarball contains it.
set -euo pipefail
tag=${1:?usage: $0 vX.Y.Z OUTDIR} out=${2:?usage: $0 vX.Y.Z OUTDIR}
[[ $tag =~ ^v([0-9]+\.[0-9]+\.[0-9]+)$ ]] || { echo "tag must look like v1.2.3" >&2; exit 2; }
ver=${BASH_REMATCH[1]}
here=$(cd "$(dirname "$0")/.." && pwd)
url=https://github.com/bydash-xyz/omdrop-bcm4360/archive/refs/tags/$tag.tar.gz
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
curl -fsSL -o "$work/src.tar.gz" "$url"
sum=$(sha256sum "$work/src.tar.gz" | cut -d' ' -f1)
# The tarball's own PKGBUILD must be the one being released.
tar -xzf "$work/src.tar.gz" -C "$work"
grep -qx "pkgver=$ver" "$work/omdrop-bcm4360-$ver/PKGBUILD" \
  || { echo "$tag's PKGBUILD doesn't say pkgver=$ver" >&2; exit 1; }
mkdir -p "$out"
sed -e "s|^source=()\$|source=(\"\$pkgname-\$pkgver.tar.gz::$url\")\nsha256sums=('$sum')|" \
    -e 's|^  cd "\$startdir"$|  cd "$srcdir/$pkgname-$pkgver"|' \
    "$work/omdrop-bcm4360-$ver/PKGBUILD" > "$out/PKGBUILD"
grep -q "^sha256sums=('$sum')" "$out/PKGBUILD" && grep -q 'cd "\$srcdir/\$pkgname-\$pkgver"' "$out/PKGBUILD" \
  || { echo "PKGBUILD layout changed; update this script" >&2; exit 1; }
cp "$work/omdrop-bcm4360-$ver/omdrop-bcm4360.install" "$out/"
echo "$out/PKGBUILD: $url sha256 $sum"
