# Maintainer: Dash Shi <1314883+bxshi@users.noreply.github.com>
#
# Omdrop radio backend for the Broadcom BCM4360 (Intel MacBooks, 2013-2017):
# AWDL in userspace over broadcom-wl, with a small patch to wl's open
# wl_linux.c shim. Broadcom's binary blob is linked unmodified and is never
# redistributed; the pacman hook patches and rebuilds the installed
# broadcom-wl-dkms in place.
pkgname=omdrop-bcm4360
pkgver=0.1.1
pkgrel=1
pkgdesc='AirDrop radio backend for Omdrop on Broadcom BCM4360 Macs (SoftMAC AWDL over broadcom-wl)'
arch=('x86_64')
url='https://github.com/bydash-xyz/omdrop-bcm4360'
license=('GPL-2.0-only')
depends=('broadcom-wl-dkms' 'dkms' 'bash' 'python' 'iproute2' 'iw' 'polkit'
         'bluez' 'python-dbus' 'python-gobject'
         'python-libarchive-c' 'python-zeroconf' 'python-ifaddr' 'patch' 'binutils')
optdepends=('networkmanager: keeps awdl0 unmanaged, and pins Wi-Fi to an AP on the AWDL channel for a session'
            'python-pillow: a thumbnail in the Ask, as sharingd sends one'
            'ethtool: reading the permanent Wi-Fi MAC')
# Each provides /usr/lib/omdrop/omdrop-discoverable and /usr/lib/omdrop/radio/.
conflicts=('brcmfmac-awdl-dkms' 'omdrop-owl')
install=omdrop-bcm4360.install
source=()

package() {
  cd "$startdir"
  local lib="$pkgdir/usr/lib/omdrop"
  install -Dm755 -t "$lib" userspace/omdrop-discoverable userspace/awdl-up userspace/send-to-peer \
    userspace/bcm4360-awdl-daemon.py userspace/awdl-mdns-respond.py userspace/awdl-airdrop-adv.py \
    userspace/ble-airdrop-adv.py userspace/airdrop-send.py userspace/bcm4360-release
  install -Dm644 -t "$lib" userspace/awdl_identity.py userspace/awdl_debug.py \
    userspace/bcm4360-radio.sh userspace/bcm4360-hook.sh
  # The hooks omdrop-core runs as root (core/docs/backend-contract.md): a
  # root-owned directory that nobody else can write, or core refuses them.
  install -dm755 "$lib/radio"
  install -Dm755 -t "$lib/radio" userspace/radio/probe userspace/radio/up userspace/radio/tick \
    userspace/radio/down userspace/radio/peers userspace/radio/diag
  install -Dm755 -t "$lib/wl" wl/apply.sh wl/gen-syms-h.sh wl/build-stock-blob-test.sh
  install -Dm644 -t "$lib/wl" wl/wl_linux.patch wl/blob-syms.txt wl/README.md
  install -Dm644 packaging/awdl0.service "$pkgdir/usr/lib/systemd/system/awdl0.service"
  install -Dm644 packaging/99-awdl-unmanaged.conf "$pkgdir/usr/lib/NetworkManager/conf.d/99-awdl-unmanaged.conf"
  install -Dm644 packaging/io.github.bydash-xyz.omdrop-bcm4360.policy \
    "$pkgdir/usr/share/polkit-1/actions/io.github.bydash-xyz.omdrop-bcm4360.policy"
  install -Dm644 packaging/omdrop-bcm4360-wl.hook "$pkgdir/usr/share/libalpm/hooks/omdrop-bcm4360-wl.hook"
  install -Dm644 -t "$pkgdir/usr/share/licenses/$pkgname" LICENSE NOTICE
  install -Dm644 -t "$pkgdir/usr/share/doc/$pkgname" README.md docs/how-it-works.md
}
