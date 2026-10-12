# omdrop-bcm4360

AirDrop on Linux for Intel MacBooks with the Broadcom **BCM4360** Wi-Fi card
(`14e4:43a0`, e.g. MacBookAir6,2), as a radio backend for the
[Omdrop](https://github.com/brentkearney/omdrop-plugin) plugin.

The BCM4360's firmware has no AWDL, the Wi-Fi link AirDrop runs on, so this
runs AWDL in userspace over Broadcom's `wl` driver. It needs a small patch to
`wl`'s open `wl_linux.c` shim. Broadcom's binary blob is linked unmodified and
isn't redistributed. [docs/how-it-works.md](docs/how-it-works.md) explains the
pieces and what it took.

Status: works in both directions with a MacBook Pro on macOS 27: Finder
AirDrop Mac → Linux at ~2.4 MB/s, and sending Linux → Mac at ~1.2 MB/s. Only
tested on a MacBookAir6,2.

## Requirements

- A BCM4360 on Arch Linux (or Omarchy) with `broadcom-wl-dkms`
  6.30.223.271 working for normal Wi-Fi.
- **A Wi-Fi network with an access point on 5 GHz channel 149.** `wl` keeps the
  radio on the access point's channel, and AWDL lives on channel 149. While
  AirDrop is on, the backend pins NetworkManager to an access point of your
  network on that channel and releases the pin when you turn AirDrop off.
- The Omdrop plugin, 0.16.0 or newer (it supports other radio backends).

It conflicts with `brcmfmac-awdl-dkms` (Apple Silicon Macs) and `omdrop-owl`
(other Wi-Fi cards): each provides the same helper.

## Install

```sh
git clone https://github.com/bxshi/omdrop-bcm4360
cd omdrop-bcm4360
makepkg -si
```

The package's pacman hook patches and rebuilds the installed `broadcom-wl-dkms`,
and does so again whenever that package is upgraded. Load the patched module
(this drops Wi-Fi for ~15 s), or reboot:

```sh
sudo modprobe -r wl && sudo modprobe wl && sudo systemctl restart wpa_supplicant
```

Then install the Omdrop plugin and turn AirDrop on from its panel, or with
`omdrop on`. To check the backend: `/usr/lib/omdrop/omdrop-discoverable probe --json`.

## Uninstall

```sh
sudo pacman -R omdrop-bcm4360
sudo pacman -S broadcom-wl-dkms     # restores the stock wl_linux.c and rebuilds
```

## Configuration

Optional files in `/etc/omdrop/`:

| File | Default | Effect |
|---|---|---|
| `pin-wifi` | `1` | `0`: don't pin Wi-Fi to an access point on the AWDL channel |
| `awdl-freq` | `5745` | AWDL channel frequency in MHz (149) |
| `infra-iface` | detected | the Wi-Fi interface `wl` drives |

The daemon reads more knobs from the same directory for experiments (for
example `tx-rate`, `tx-schedule`, `addba-status`, `rssi-sync-threshold`); grep
`ident.knob(` in `userspace/bcm4360-awdl-daemon.py` for the list and defaults.

## Development

```sh
python3 -m unittest discover -s tests       # includes the privacy check
wl/build-stock-blob-test.sh /tmp/wlbuild    # build wl.ko out of tree
tools/wl-swap.sh test /tmp/wlbuild/src/wl.ko   # try it; `tools/wl-swap.sh stock` to go back
```

`tests/test_privacy.py` fails on MAC or IP addresses, link-local addresses and
email addresses that aren't protocol constants. With a list of your own
identifiers in `~/.config/omdrop-bcm4360/private-identifiers.txt`, one per line,
it also fails on any of those, in any spelling. Please run it before sending
logs or captures.

When sharing logs, remove device names, network names and your router's MAC.
AWDL addresses rotate and are fine.

## Credits

The AirDrop protocol side (sender, mDNS responder, BLE advert, identity) and the
helper's lifecycle come from [omdrop-awdl](https://github.com/brentkearney/omdrop-awdl)
by Brent Kearney; see [NOTICE](NOTICE). The approach follows
[OWL](https://github.com/seemoo-lab/owl) and
[OpenDrop](https://github.com/seemoo-lab/opendrop) by the Secure Mobile
Networking Lab at TU Darmstadt.

GPL-2.0-only. Not affiliated with Apple or Broadcom.
