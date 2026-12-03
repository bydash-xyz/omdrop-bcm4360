# omdrop-bcm4360

AirDrop on Linux for Intel MacBooks with the Broadcom **BCM4360** Wi-Fi card
(`14e4:43a0`, e.g. MacBookAir6,2), as a radio backend for the
[Omdrop](https://github.com/netmojo-systems/omdrop-plugin) plugin. It provides
the radio hooks omdrop-core runs, and the older `omdrop-discoverable` helper
for plugins without core.

The BCM4360's firmware has no AWDL, the Wi-Fi link AirDrop runs on, so this
runs AWDL in userspace over Broadcom's `wl` driver. It needs a small patch to
`wl`'s open `wl_linux.c` shim. Broadcom's binary blob is linked unmodified and
isn't redistributed. [docs/how-it-works.md](docs/how-it-works.md) explains the
pieces and what it took.

Status: works in both directions with a MacBook Pro on macOS 27: Finder
AirDrop Mac → Linux at ~2.4 MB/s, and sending Linux → Mac at ~1.2 MB/s. Only
tested on a MacBookAir6,2, with omdrop-core 0.1.5 and with the plugin's own helper.

## Requirements

- A BCM4360 on Arch Linux (or Omarchy) with `broadcom-wl-dkms`
  6.30.223.271 working for normal Wi-Fi.
- **A Wi-Fi network with an access point on 5 GHz channel 149** (see below).
- The Omdrop plugin. With omdrop-core installed (plugin 0.18.0 or newer), core
  runs this backend's hooks in `/usr/lib/omdrop/radio/`. Older plugins from
  0.16.0 use `/usr/lib/omdrop/omdrop-discoverable`.

### Why channel 149

Macs and iPhones run AWDL on fixed channels: 6 at 2.4 GHz and one at 5 GHz,
which is 149 in the US. That is Apple's choice, not your router's: a Mac whose
own Wi-Fi is on 6 GHz still uses 149 for AirDrop. `wl` can only be on one
channel at a time, and it follows your Wi-Fi connection, so AirDrop works only
while that connection is on 149. An access point using 80 MHz across 149-161
counts only if its primary channel is 149.

- If your network has an access point on 149, nothing to do.
- If you can set your router's 5 GHz channel, set it to 149.
- Without one, AirDrop won't work while connected; `omdrop doctor` says so.
- Some regions may use a different 5 GHz AWDL channel. Set it in
  `/etc/omdrop/awdl-freq` (MHz); the messages name the configured channel.

### What it changes while AirDrop is on

For the session, and only in memory:

- It pins your NetworkManager connection to an access point of the same
  network on the AWDL channel (`nmcli connection modify --temporary ... bssid`),
  reconnecting to it if needed. `--temporary` never reaches disk, so a reboot
  or a NetworkManager restart clears it too.
- It turns Wi-Fi power save off, and creates `/run/omdrop-wifi-powersave-off`
  so power-tuning scripts can leave it alone.
- It puts `wl` in monitor mode alongside your connection.

Turning AirDrop off undoes all three without dropping Wi-Fi. So does the
window expiring, and so does anything going wrong: under omdrop-core the AWDL
daemon runs as the transient unit `omdrop-bcm4360-awdld.service`, whose
`ExecStopPost` releases the pin however the daemon ends, a crash or `kill -9`
included. If core's supervisor itself dies, the daemon stops within a minute
of its last heartbeat and releases them the same way. Nobody is left stuck to
one access point.

It conflicts with `brcmfmac-awdl-dkms` (Apple Silicon Macs) and `omdrop-owl`
(other Wi-Fi cards): each provides the same helper.

## Install

From a release: download `PKGBUILD` and `omdrop-bcm4360.install` from the
[latest release](https://github.com/bydash-xyz/omdrop-bcm4360/releases/latest)
into an empty directory and run `makepkg -si` there. That PKGBUILD fetches the
release's source tarball and checks it against a pinned sha256.

Or from a clone:

```sh
git clone https://github.com/bydash-xyz/omdrop-bcm4360
cd omdrop-bcm4360
makepkg -si
```

The package's pacman hook patches and rebuilds the installed `broadcom-wl-dkms`,
and does so again whenever that package is upgraded (an upgrade replaces the
patched `wl_linux.c` with Broadcom's). It patches only a Broadcom blob it was
tested with, matched by sha256: the patch uses fixed offsets into the blob's
private structures, so on any other blob it refuses and leaves the stock driver,
and your Wi-Fi, as they are. Load the patched module
(this drops Wi-Fi for ~15 s), or reboot:

```sh
sudo modprobe -r wl && sudo modprobe wl && sudo systemctl restart wpa_supplicant
```

Then install the Omdrop plugin and turn AirDrop on from its panel, or with
`omdrop on`. To check the backend: `/usr/lib/omdrop/radio/probe --json`
(or `omdrop doctor`). If AirDrop stops working after an update, check that
`/proc/brcm_awdl0` exists; if not, run `sudo /usr/lib/omdrop/wl/apply.sh` and
reload `wl`.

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
| `awdl-freq` | `5745` | AWDL 5 GHz channel frequency in MHz (5745 = channel 149) |
| `infra-iface` | detected | the Wi-Fi interface `wl` drives |
| `af-log` | `0` | `1`: log every AWDL action frame to `/run/awdl-discoverable/af.log` (rolls over at 1 MiB), for `airdrop-send.py --af-log` and debugging |
| `experimental-bcm43224` | absent | create this file to opt in to experimental BCM43224 (`14e4:4353`, d11 corerev 23; tested on a MacBookAir5,2) support |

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
helper's lifecycle come from [omdrop-awdl](https://github.com/netmojo-systems/omdrop-awdl)
by Brent Kearney; see [NOTICE](NOTICE). The approach follows
[OWL](https://github.com/seemoo-lab/owl) and
[OpenDrop](https://github.com/seemoo-lab/opendrop) by the Secure Mobile
Networking Lab at TU Darmstadt.

GPL-2.0-only. Not affiliated with Apple or Broadcom.
