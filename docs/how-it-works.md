# How it works

AirDrop runs over AWDL, Apple's Wi-Fi peer-to-peer link. Apple Silicon Macs
have Broadcom firmware that speaks AWDL, which is what
[omdrop-awdl](https://github.com/brentkearney/omdrop-awdl) drives. The
BCM4360 in 2013–2017 Intel MacBooks runs Broadcom's `wl` driver on Linux,
whose firmware has no AWDL. So this backend does AWDL in userspace, much as
[OWL](https://github.com/seemoo-lab/owl) does on cards with open drivers.

## Pieces

| Piece | Does |
|---|---|
| `wl/wl_linux.patch` | Patches `wl`'s open `wl_linux.c` shim: raw 802.11 transmit on the `radiotap0` monitor interface, honouring the radiotap Rate field; `.ndo_siocdevprivate` for wl iovars; and `/proc/brcm_awdl0` to read and write a few hardware settings (address table, MAC control, host flags, shared memory) and to create a station entry for a peer. |
| `wl/gen-syms-h.sh` | Lets the shim call a handful of `wl`'s internal functions without modifying Broadcom's blob (below). |
| `userspace/bcm4360-awdl-daemon.py` | The AWDL engine. Bridges the `awdl0` TAP interface to `radiotap0`: sends AWDL action frames (sync, channel sequence, election, service records for `_airdrop._tcp`), parses peers' frames, follows the elected master's availability windows, and translates Ethernet frames on `awdl0` to and from AWDL data frames. |
| `userspace/omdrop-discoverable` | The Omdrop helper (`start` / `stop` / `status` / `peers` / `probe`). Runs the daemon, the mDNS responder and the BLE advert for a session, and holds the session's Wi-Fi settings. |
| `userspace/awdl-up` | Creates `awdl0` with the Wi-Fi card's MAC and the matching IPv6 link-local address. |
| omdrop-awdl's `send-to-peer`, `airdrop-send.py`, `awdl-mdns-respond.py`, `awdl-airdrop-adv.py`, `ble-airdrop-adv.py`, `awdl_identity.py`, `awdl_debug.py` | Taken from omdrop-awdl; see `NOTICE` for what changed. |

The Omdrop plugin's receiver (`airdrop-serve.py` on `awdl0`, TCP 8771) and
sender UI are unchanged.

## Calling into `wl` without modifying the blob

`wl.ko` is the open shim linked with Broadcom's proprietary
`wlc_hybrid.o_shipped`. The shim needs some functions that are local symbols in
the blob (`wl/blob-syms.txt`). The blob has a single `.text` section, so each of
those functions sits at a fixed distance from the global `wlc_attach`.
`gen-syms-h.sh` reads the distances from `nm` of the installed blob and writes
`asm(".set wlc_X, wlc_attach+OFF")` aliases into `awdl_blob_syms.h`, which the
patched shim includes. gcc's direct calls then become ordinary relocations
against `wlc_attach` plus an offset, resolved when the module loads. (`ld
--defsym` doesn't work here: in the module's `ld -r` link it produces absolute
symbols.) The blob is linked exactly as shipped and is never redistributed.

## What it took

Measured against a MacBook Pro on macOS 27. The numbers are from those runs.

- **Use the card's own MAC for `awdl0`.** The radio only acknowledges frames
  addressed to its own MAC, and only matches acknowledgements sent back to it.
  A separate AWDL address lost every ACK in both directions.
- **Keep our address in the hardware address table.** Turning on monitor mode
  cleared the radio's entry for its own MAC, after which it stopped ACKing
  frames sent to it. The daemon writes the entry back at start (through
  `/proc/brcm_awdl0`).
- **Don't let the Mac pick 802.11ax.** The Mac sent its unicast data to us as
  HE (802.11ax) frames, which an 802.11ac radio can't decode: every frame after
  our CTS failed its checksum, and their L-SIG lengths had the HE signature
  (1 mod 3). The trigger is one bit in the AWDL data-path TLV (type 12): bit 8
  of the 16-bit word at offset 6 of its tail. Clearing it makes the Mac send HT
  (MCS 7), which we decode and ACK. Advertising HT20 without LDPC, MCS 0–7, and
  leaving out TLV 33 are also part of the working profile.
- **Stay on channel 149.** `wl` is single-channel: the radio sits wherever the
  access point is. AWDL's 5 GHz channel is 149, so a Wi-Fi link on another
  channel loses the peer. For each session, `omdrop on` pins NetworkManager
  (in memory, `--temporary`) to an access point of the same network on
  5745 MHz, reconnecting only if needed, and `omdrop off` releases the pin
  without dropping Wi-Fi. Knobs: `/etc/omdrop/pin-wifi` (0 disables),
  `/etc/omdrop/awdl-freq`.
- **Send only when the peer listens.** Unicast to a peer is queued and released
  only in the slots where that peer's channel sequence is on our channel
  (the Mac used 2 of 16). Unscheduled sending was slower (20 MB in 22.6 s vs
  16.8 s).
- **Send at 54 Mbps, not 6.** The shim used to pass rate 0 (the lowest basic
  rate); it now honours the radiotap Rate field. Linux → Mac 20 MB: 97 s →
  16.8 s.
- **Accept Block Ack.** Accepting the Mac's ADDBA: 0.3% loss over 300 × 1400 B
  pings at 100/s, against 3.0% when declining.
- **Don't drop the Mac's frames as duplicates.** Apple restarts sequence numbers
  per data path; duplicate detection is now 802.11-style (retry bit and the same
  transmitter, TID and sequence), with a 128-entry window.
- **Keep up with bursts.** A BPF filter on `radiotap0` keeps only frames for the
  AWDL BSSID (~11× fewer), with an 8 MB receive buffer drained fully on each
  wakeup. 14,213 of 14,213 TCP segments of a bulk transfer reached `awdl0`.
- **Power save off for the session.** `omdrop on` turns Wi-Fi power save off
  and creates `/run/omdrop-wifi-powersave-off`, so a power-tuning script can
  leave it alone; `omdrop off` restores it.

Result: Mac → Linux 20 MB in 8–10 s (~2.4 MB/s), Linux → Mac 20 MB in 16.8 s
(~1.2 MB/s), files sha256-identical.

## Limits

- Only tested on the BCM4360 (`14e4:43a0`) in a MacBookAir6,2, with one macOS 27
  Mac. Other chips `wl` drives may behave differently.
- Your Wi-Fi network needs an access point on 5 GHz channel 149. Without one,
  AirDrop doesn't work while Wi-Fi is connected.
- A Mac only sends to an AWDL peer while its AirDrop UI is open, as with any
  AirDrop receiver.
- `/run/awdl-discoverable/af.log` (every action frame heard) grows ~40 MB/h on
  tmpfs during a session.

## Debugging

- `tools/wl-swap.sh test KO | stock` loads a test `wl.ko` (from
  `wl/build-stock-blob-test.sh`) or the installed one, stopping and starting
  Omdrop around the reload and falling back if Wi-Fi doesn't return.
- `tools/sniff.py`, `tools/timeline.py`, `tools/synccheck.py`,
  `tools/bulkcap.py`: watch AWDL frames, a peer's handshake timeline, our sync
  against a peer's, and data-path completeness on `radiotap0` / `awdl0`.
- `tools/wlcnt.py`: dump or watch the `wl` counters.
- `echo "mctrl 00800000 00800000" | sudo tee /proc/brcm_awdl0` keeps frames
  with bad checksums on `radiotap0` (write `00000000` to undo); that is how the
  802.11ax frames showed up.
- macOS treats `awdl0` as a restricted interface: a script on the Mac can't
  open TCP over it without AirDrop's entitlement (the Mac answers our SYN-ACK
  with a RST). Test Mac → Linux with Finder's AirDrop window.
