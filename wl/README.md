# broadcom-wl (BCM4360) changes for SoftMAC AWDL

Changes to Arch's `broadcom-wl-dkms` 6.30.223.271-49 that the BCM4360 backend
(`userspace/bcm4360-awdl-daemon.py`) needs. Only the open `wl_linux.c` shim is
changed. The proprietary `wlc_hybrid.o_shipped` is linked exactly as shipped:
it is neither redistributed nor modified.

| File | What |
|---|---|
| `wl_linux.patch` | Raw 802.11 TX on `radiotap0` (MTU 2304) through `wlc_send80211_specified` (honours the radiotap Rate field, OFDM 6-54 Mbps), `.ndo_siocdevprivate` for wl iovars, and `/proc/brcm_awdl0`, mode 0600 because it shows peer addresses (read/write the d11 AMT, MHF, mctrl, SHM; create an SCB; plus `restore-own` via `wlc_set_mac` on corerev 23). |
| `blob-syms.txt` | The blob's internal `wlc_*` functions those hooks call. |
| `gen-syms-h.sh` | Writes `awdl_blob_syms.h`: for each name, `asm(".set wlc_X, wlc_attach+OFF")`, with OFF read from `nm` of the stock blob. The blob has one `.text` section, so gcc's direct calls become relocations against the global `wlc_attach` plus that offset, resolved at module load. (`ld --defsym` doesn't work here: in the module's `ld -r` link it yields absolute symbols.) |
| `apply.sh` | Backs up `wl_linux.c`, puts back a stock blob if an older version of this script patched it, patches the shim, generates the header, `dkms build/install`. |
| `build-stock-blob-test.sh` | The same build out of tree, installing nothing; load it with `tools/wl-swap.sh`. |

Install: `sudo wl/apply.sh`, then `modprobe -r wl && modprobe wl && systemctl
restart wpa_supplicant`. Revert: restore `wl_linux.c.awdl-orig` and rebuild.

`/proc/brcm_awdl0` write commands (corerev >= 40): `amt <idx> <mac> <attr>`,
`amtinfo <idx> <v>`, `mhf <idx> <mask> <val>`, `mctrl <mask> <val>`,
`shm <off> <val>`, `scb <mac>`. On corerev 23 (BCM43224, no AMT), reads report
`addrmatch: legacy-23` and writes accept `restore-own` (calls `wlc_set_mac` on
the primary bsscfg) and `mctrl <mask> <val>`.
The daemon uses it to keep the station MAC in the hardware match table (d11 only
ACKs and answers RTS for its own address). Debug: `mctrl 00800000 00800000`
(MCTL_KEEPBADFCS) shows undecodable PPDUs on radiotap0.

While a session runs, `omdrop on` holds Wi-Fi power save off and creates
`/run/omdrop-wifi-powersave-off`, so a power-tuning script can check for it
instead of turning power save back on. See `docs/how-it-works.md`.
