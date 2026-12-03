#!/usr/bin/env python3
"""BCM4360 SoftMAC AWDL daemon (broadcom-wl + radiotap0), e.g. for MacBookAir6,2.

Bridges awdl0 (Linux TAP interface with EUI-64 IPv6 link-local) to radiotap0
(raw 802.11 monitor injection/reception on wl.ko) while the Wi-Fi link stays associated:
  - Emits modern Apple AWDL PSF (subtype 0) & MIF (subtype 3) Action frames
    (Variant ES: Sync Params, ChanSeq, Election v1/v2, Service Params E6 bloom
    filter, 47B Data Path State, HT/VHT capabilities, Arpa hostname, and
    _airdrop._tcp PTR/SRV/TXT Service Response TLVs).
  - Parses incoming AWDL PSF/MIF Action frames from nearby iPhones, iPads, and
    Macs, updates /run/awdl-discoverable/peers.json & af.log, synchronizes
    election/master state, and pins peer EUI-64 IPv6 link-local neighbors on
    awdl0 so kernel TCP/IPv6 connections never block on NDP multicast.
  - Translates Ethernet II / Apple-SNAP frames on awdl0 <-> 802.11 AWDL Data
    frames (BSSID 00:25:00:ff:94:73, SNAP OUI 00:17:f2) on radiotap0.
"""
import argparse
import errno
import fcntl
import json
import os
import re
import select
import signal
import collections
import socket
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import awdl_identity as ident

TUNSETIFF = 0x400454CA
IFF_TAP = 0x0002
IFF_NO_PI = 0x1000
ETH_P_ALL = 0x0003

AWDL_BSSID = bytes.fromhex("002500ff9473")
AWDL_MCAST = bytes.fromhex("01005e900000")
APPLE_OUI = b"\x00\x17\xf2"
AWDL_SNAP_HDR = b"\xaa\xaa\x03\x00\x17\xf2\x08\x00\x03\x04"
RADIOTAP_TX_HDR = struct.pack("<BBHI", 0, 0, 8, 0)


# Classic BPF for radiotap0: keep only frames whose A3 is the AWDL BSSID
# (AWDL action frames, ADDBA, data). The radio is in promiscuous mode on a
# busy infra channel; without this the daemon parsed every AP frame in Python
# and its socket overflowed during bulk transfers, dropping AWDL data.
# X = radiotap length (little endian at offset 2), then compare [X+16..X+21].
AWDL_BPF = [
    (0x30, 0, 0, 3), (0x64, 0, 0, 8), (0x07, 0, 0, 0),           # X = rtap[3] << 8
    (0x30, 0, 0, 2), (0x4C, 0, 0, 0), (0x07, 0, 0, 0),           # X |= rtap[2]
    (0x40, 0, 0, 16), (0x15, 0, 3, 0x002500FF),                    # A3[0:4]
    (0x48, 0, 0, 20), (0x15, 0, 1, 0x9473),                        # A3[4:6]
    (0x06, 0, 0, 0x40000), (0x06, 0, 0, 0),
]


def attach_awdl_filter(sock):
    import ctypes
    prog = b"".join(struct.pack("HBBI", *i) for i in AWDL_BPF)
    buf = ctypes.create_string_buffer(prog)
    fprog = struct.pack("HL", len(AWDL_BPF), ctypes.addressof(buf))
    sock.setsockopt(socket.SOL_SOCKET, 26, fprog)  # SO_ATTACH_FILTER
    return buf  # keep the program alive as long as the socket


def radiotap_rate_hdr(rate_500k):
    """Radiotap header carrying only the Rate field. The patched wl_linux.c
    passes it to wlc_send80211_specified as a legacy ratespec (OFDM only);
    without it wl sends at its lowest basic rate, 6 Mbps."""
    if not rate_500k:
        return RADIOTAP_TX_HDR
    return struct.pack("<BBHIB", 0, 0, 9, 1 << 2, rate_500k)

CHFLAGS = {6: 0x2B, 44: 0x1D, 46: 0x1D, 149: 0x1D, 151: 0x1D, 0: 0x00}
SERVICE_E6 = bytes.fromhex("0000008800b02008000120020441")
# HT20, no LDPC, MCS 0-7: the profile verified end to end with a macOS 27 Mac.
# (Apple's own TLV is 00006f001fffff0000: LDPC, HT40, SGI40, MCS 0-15.)
HTCAP = bytes.fromhex("00002c001fff000000")
VHTCAP = bytes.fromhex("bf0c36008003faff0000faff0000")
# Byte 4 is the infra channel: macOS logs it as "(SDB:infra on N)" and the
# copied value (37) told the peer our infra link was somewhere it is not.
TLV33 = bytes.fromhex("0100000025860100000000000000")
DP_HEAD = bytes.fromhex("639f55530007000000000000000000")
# Apple's tail (0400 00000000 7d19 0000 + four per-device counters) with one
# bit cleared: bit 8 of the 16-bit word at offset 6 (0x197d -> 0x187d). With
# it set, a macOS 27 Mac logs us as "SDB" and sends unicast data as HE
# (802.11ax) SU PPDUs, which the 11ac BCM4360 cannot decode; cleared, it sends
# HT. Bisected 2026-10-11 (docs/bcm4360-findings.md).
DP_TAIL = bytes.fromhex("0400000000007d180000910600006daa050080590000f4120000")


def tlv(t, body):
    return bytes([t]) + struct.pack("<H", len(body)) + body


def strip_tlvs(body, omit):
    out, off = b"", 0
    while off + 3 <= len(body):
        t = body[off]
        n = struct.unpack_from("<H", body, off + 1)[0]
        if t not in omit:
            out += body[off : off + 3 + n]
        off += 3 + n
    return out + body[off:]


def lbl(s):
    return bytes([len(s)]) + s


def sr_record(name_bytes, rtype, rdata):
    return (
        struct.pack("<H", len(name_bytes) + 1)
        + name_bytes
        + bytes([rtype])
        + struct.pack("<H", len(rdata))
        + b"\x00\x00"
        + rdata
    )


def eui64_ll_str(mac_bytes):
    b = bytearray(mac_bytes)
    b[0] ^= 0x02
    eui = b[:3] + b"\xff\xfe" + b[3:]
    groups = [f"{(eui[i] << 8) | eui[i + 1]:x}" for i in range(0, 8, 2)]
    return "fe80::" + ":".join(groups)


def freq_to_chan(freq_mhz):
    if 2412 <= freq_mhz <= 2472:
        return (freq_mhz - 2407) // 5
    if freq_mhz == 2484:
        return 14
    if 5180 <= freq_mhz <= 5825:
        return (freq_mhz - 5000) // 5
    return 149


def chan_to_freq(ch):
    if ch == 14:
        return 2484
    if 1 <= ch <= 13:
        return 2407 + 5 * ch
    return 5000 + 5 * ch


def detect_active_channel(infra_if="wlan0"):
    try:
        out = subprocess.run(
            ["iw", "dev", infra_if, "link"],
            capture_output=True,
            text=True,
            timeout=1.5,
        ).stdout
        m = re.search(r"freq:\s*(\d+)", out)
        if m:
            ch = freq_to_chan(int(m.group(1)))
            if ch > 0:
                return ch
    except Exception:
        pass
    try:
        forced = int(ident.knob("peer-chan", "149"))
        if forced > 0:
            return forced
    except Exception:
        pass
    return 149


def open_tap(ifname):
    fd = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
    ifr = struct.pack("16sH14x", ifname.encode("ascii"), IFF_TAP | IFF_NO_PI)
    fcntl.ioctl(fd, TUNSETIFF, ifr)
    return fd


def ensure_monitor_up(mon_if="radiotap0"):
    try:
        with open("/proc/brcm_monitor0", "rb") as f:
            cur = f.read().strip()
        if cur != b"3":
            with open("/proc/brcm_monitor0", "wb") as f:
                f.write(b"3\n")
    except OSError:
        pass
    for _ in range(25):
        if os.path.exists(f"/sys/class/net/{mon_if}"):
            break
        time.sleep(0.05)
    subprocess.run(["ip", "link", "set", "dev", mon_if, "up"], check=False)


def stop_monitor():
    try:
        with open("/proc/brcm_monitor0", "wb") as f:
            f.write(b"0\n")
    except OSError:
        pass


# The action-frame log, when enabled, rolls over at this size.
AF_LOG_MAX = 1 << 20


class AwdlSoftMacDaemon:
    def __init__(self, awdl_if="awdl0", mon_if="radiotap0", run_dir="/run/awdl-discoverable", port=8771, adv_flags=137):
        self.awdl_if = awdl_if
        self.mon_if = mon_if
        self.run_dir = run_dir
        self.port = port
        self.adv_flags = adv_flags
        self.heartbeat = None
        self.heartbeat_timeout = 60.0
        self.af_log = ident.knob("af-log", "0") == "1"
        os.makedirs(self.run_dir, exist_ok=True)

        self.self_mac = ident.mac_of(self.awdl_if)
        self.self_mac_str = ":".join(f"{b:02x}" for b in self.self_mac)
        self.infra_if = ident.infra_iface() or "wlan0"
        self.infra_mac = self.self_mac
        self.host_bytes = ident.awdl_host().encode("ascii")
        self.flags_bytes = f"flags={self.adv_flags}".encode("ascii")

        self.active_chan = detect_active_channel(self.infra_if)
        self.self_metric = int(ident.knob("election-metric", "100") or "100")
        self.rssi_threshold = int(ident.knob("rssi-sync-threshold", "-90") or "-75")

        # Sync & election state
        self.t0_us = int(time.monotonic() * 1_000_000)
        self.sync_aw_base = 0
        self.aw_period_tu = 16
        self.presence_mode = 4
        self.af_period_tu = 110
        self.master_mac = self.self_mac
        self.sync_mac = self.self_mac
        self.distance = 0
        self.master_metric = self.self_metric
        self.recent_tx_frames = []
        # Unicast TX scheduling: dst MAC -> [(enqueue time, frame)], released
        # only while that peer's channel sequence puts it on our channel.
        self.tx_queue = {}
        self.peer_slots = {}
        self.peer_clocks = {}
        self.peer_last_rx = {}
        self.last_reactive_tx = 0.0
        self.dot11_seq = 1
        self.awdl_data_seq = 1
        self.af_tick = 0
        self.tx_action_cnt = 0
        self.rx_action_cnt = 0
        self.tx_data_cnt = 0
        self.rx_data_cnt = 0

        self.peers = {}
        self.pinned_macs = set()
        self.rx_seqs = {}
        # rate-caps: vht (HT+VHT), ht (HT only), legacy (neither; the peer
        # then sends us data at OFDM rates).
        # ht-capinfo: hex override of the HT Capabilities Info field (bytes
        # 2-3 of HTCAP; default 006f = LDPC|HT40|SMPS off|SGI20|SGI40).
        ht = bytearray(HTCAP)
        capinfo = ident.knob("ht-capinfo", "")
        if capinfo:
            ht[2:4] = struct.pack("<H", int(capinfo, 16))
        ht = bytes.fromhex(ident.knob("ht-tlv", "")) or bytes(ht)  # raw TLV 7 body
        self.caps_tlvs = {
            "vht": tlv(7, ht) + tlv(17, VHTCAP),
            "ht": tlv(7, ht),
            "legacy": b"",
        }[ident.knob("rate-caps", "ht")]
        self.addba_status = int(ident.knob("addba-status", "0") or "0")
        # tx-rate: unicast data rate in 500 kbps units (108 = 54 Mbps; 0 = wl default)
        self.tx_rate_hdr = radiotap_rate_hdr(int(ident.knob("tx-rate", "108") or "0"))
        # tx-schedule: 1 = hold unicast for the peer's on-channel slots, 0 = send at once
        self.tx_schedule = ident.knob("tx-schedule", "1") != "0"
        # awdl-version: Version TLV byte (major<<4|minor), device class 1 = macOS.
        # a2 (10.2) is what current macOS sends; OWL uses 3e.
        self.version_tlv = bytes([int(ident.knob("awdl-version", "30"), 16), 0x01])
        self.running = True

    def now_us(self):
        return int(time.monotonic() * 1_000_000)

    def current_aw_and_rem_tu(self, now_us, t0_us=None, sync_aw_base=None):
        if t0_us is None:
            t0_us = self.t0_us
        if sync_aw_base is None:
            sync_aw_base = self.sync_aw_base
        elapsed_us = max(0, now_us - t0_us)
        elapsed_tu = elapsed_us >> 10  # 1 TU = 1024 us
        eaw_tu = self.aw_period_tu * self.presence_mode  # 64 TU
        aw_seq = (
            sync_aw_base
            + (elapsed_tu % eaw_tu) // self.aw_period_tu
            + self.presence_mode * (elapsed_tu // eaw_tu)
        ) & 0xFFFF
        rem_in_eaw = eaw_tu - (elapsed_tu % eaw_tu)
        return aw_seq, rem_in_eaw

    def ensure_own_amt(self, path="/proc/brcm_awdl0"):
        """d11 only ACKs (and answers RTS with CTS) for addresses in its match
        table. Monitor mode can clear our own address; without it every unicast
        frame to us goes unanswered. On corerev >= 40 this writes AMT slot 63;
        on corerev 23 (no AMT) it triggers `restore-own`. Needs patched wl."""
        mac = ":".join(f"{b:02x}" for b in self.self_mac)
        try:
            with open(path) as f:
                state = f.read()
            if state.strip() == "addrmatch: legacy-23":
                with open(path, "w") as f:
                    f.write("restore-own\n")
                return
            if f"amt[63]: {mac} attr=0x8008" not in state:
                with open(path, "w") as f:
                    f.write(f"amt 63 {mac} 8008\n")
        except OSError:
            pass

    def on_channel_slots(self, seq16):
        """Slots (0-15) of a peer's 16-entry legacy channel sequence on which
        it sits in our 5 GHz block. Each slot is 4 AWs (step count 3)."""
        lo, hi = (self.active_chan - 8, self.active_chan + 16) if self.active_chan > 14 else (self.active_chan, self.active_chan)
        return {i for i in range(16) if len(seq16) >= 2 * i + 2 and lo <= seq16[2 * i + 1] <= hi}

    def peer_on_channel(self, dst, now_us):
        """True while `dst` is expected to be listening on our active channel.
        Uses a 25 ms fast path after any recent RX from the peer, otherwise
        checks the peer's own AW clock with guard margins on slot transitions."""
        slots = self.peer_slots.get(dst)
        if not slots:
            return True  # unknown schedule: send right away
        if (time.monotonic() - self.peer_last_rx.get(dst, 0.0)) < 0.025:
            return True
        clk = self.peer_clocks.get(dst)
        if clk is not None:
            aw, rem_tu = self.current_aw_and_rem_tu(now_us, clk[0], clk[1])
        else:
            aw, rem_tu = self.current_aw_and_rem_tu(now_us)
        slot = (aw >> 2) & 15
        if slot not in slots:
            return False
        prev_on = ((slot - 1) & 15) in slots
        next_on = ((slot + 1) & 15) in slots
        eaw_tu = self.aw_period_tu * self.presence_mode
        if not prev_on and rem_tu > eaw_tu - 12:
            return False
        if not next_on and rem_tu < 10:
            return False
        return True

    def flush_tx_queue(self, raw_sock, force=False):
        now = time.monotonic()
        now_us = self.now_us()
        for dst in list(self.tx_queue):
            q = self.tx_queue[dst]
            if not q:
                del self.tx_queue[dst]
                continue
            if force or not self.tx_schedule or self.peer_on_channel(dst, now_us) or now - q[0][0] > 1.0:
                for _, fr in q:
                    try:
                        raw_sock.send(fr)
                    except OSError as e:
                        print(f"tx err (len={len(fr)}): {e}", flush=True)
                del self.tx_queue[dst]

    def build_chanseq_legacy(self):
        ch = self.active_chan
        forced = ident.knob("chanseq-legacy", "")
        if forced and len(forced) == 4:
            pair = bytes.fromhex(forced)
        else:
            leg_c = 151 if ch == 149 else (46 if ch == 44 else ch)
            flag = CHFLAGS.get(leg_c, 0x2B if leg_c <= 14 else 0x1D)
            pair = bytes([flag, leg_c])
        hdr = bytes([15, 1, 0, 3]) + struct.pack("<H", 0xFFFF)
        return hdr + (pair * 16)

    def build_chanseq_opclass(self):
        ch = self.active_chan
        forced = ident.knob("opclass", "")
        opclass = int(forced, 16) if forced else (0x51 if ch <= 14 else 0x80)
        hdr = bytes([15, 3, 0, 3]) + struct.pack("<H", 0xFFFF)
        return hdr + (bytes([ch, opclass]) * 16)

    def build_sync_params(self, now_us):
        aw_seq, rem_tu = self.current_aw_and_rem_tu(now_us)
        ch = self.active_chan
        b = struct.pack("<BHBB", ch, rem_tu, 0, 0)
        b += struct.pack("<HHH", self.aw_period_tu, self.af_period_tu, 0x1800)
        b += struct.pack("<HHH", 16, 16, 0)
        b += bytes([3, 3, 3, 3])
        b += self.master_mac
        b += bytes([self.presence_mode, 0])
        b += struct.pack("<HH", aw_seq, 0)
        return b + self.build_chanseq_legacy() + b"\x00\x00"

    def build_election_v1(self):
        return (
            struct.pack("<BHBB", 0, 0, self.distance & 0xFF, 0)
            + self.master_mac
            + struct.pack("<II", self.master_metric, self.self_metric)
            + b"\x00\x00"
        )

    def build_election_v2(self):
        return (
            self.master_mac
            + self.sync_mac
            + struct.pack(
                "<IIIIIII",
                0,
                self.distance,
                self.master_metric,
                self.self_metric,
                0,
                0,
                0,
            )
        )

    def build_datapath_e(self):
        # dp-tlv: raw hex override of the Data Path State TLV 12 body.
        raw = ident.knob("dp-tlv", "")
        if raw:
            return bytes.fromhex(raw.replace("INFRA", self.infra_mac.hex()))
        return DP_HEAD + self.infra_mac + DP_TAIL

    def build_arpa(self):
        return b"\x03" + lbl(self.host_bytes) + b"\xc0\x0c"

    def build_service_responses(self):
        sid = lbl(self.self_mac.hex().encode("ascii"))
        ptr = sr_record(b"\xc0\x07", 12, sid + b"\xc0\x00")
        srv = sr_record(
            sid + b"\xc0\x07",
            33,
            struct.pack(">HHH", 0, 0, self.port) + lbl(self.host_bytes) + b"\xc0\x0c",
        )
        txt = sr_record(sid + b"\xc0\x07", 16, lbl(self.flags_bytes))
        return tlv(16, self.build_arpa()) + tlv(2, ptr) + tlv(2, srv) + tlv(2, txt)

    def build_action_frame(self, subtype=0):
        now = self.now_us() & 0xFFFFFFFF
        af_hdr = (
            bytes([127])
            + APPLE_OUI
            + struct.pack("<BBBBII", 8, 0x10, subtype, 0, now, now)
        )
        body = (
            tlv(4, self.build_sync_params(self.now_us()))
            + tlv(5, self.build_election_v1())
            + tlv(18, self.build_chanseq_opclass() + b"\x00\x00\x00")
            + tlv(24, self.build_election_v2())
            + tlv(12, self.build_datapath_e())
            + self.caps_tlvs
            + tlv(33, TLV33[:4] + bytes([self.active_chan]) + TLV33[5:])
        )
        if subtype == 3:  # MIF carries Arpa + Version + Service Params + _airdrop._tcp Service Responses
            body += (
                tlv(16, self.build_arpa())
                + tlv(21, self.version_tlv)
                + tlv(6, SERVICE_E6)
                + self.build_service_responses()[len(tlv(16, self.build_arpa())):]
                + b"\x00\x00\x00\x00\x00\x00"
            )
        else:
            body += tlv(6, SERVICE_E6) + tlv(21, self.version_tlv)

        # omit-tlvs: comma-separated TLV types to leave out (experiments).
        omit = {int(x) for x in ident.knob("omit-tlvs", "").split(",") if x.strip()}
        if omit:
            body = strip_tlvs(body, omit)

        seq_ctrl = (self.dot11_seq & 0xFFF) << 4
        self.dot11_seq = (self.dot11_seq + 1) & 0xFFF
        mac_hdr = (
            struct.pack("<HH", 0x00D0, 0)
            + AWDL_MCAST
            + self.self_mac
            + AWDL_BSSID
            + struct.pack("<H", seq_ctrl)
        )
        return RADIOTAP_TX_HDR + mac_hdr + af_hdr + body

    def wrap_data_frame(self, eth_frame):
        if len(eth_frame) < 14:
            return None
        dst_mac = eth_frame[0:6]
        proto_or_len = struct.unpack_from("!H", eth_frame, 12)[0]
        if proto_or_len >= 0x0600:
            seq = self.awdl_data_seq & 0xFFFF
            self.awdl_data_seq = (self.awdl_data_seq + 1) & 0xFFFF
            llc_snap = (
                AWDL_SNAP_HDR
                + struct.pack("<HH", seq, 0)
                + eth_frame[12:]
            )
        else:
            llc_snap = eth_frame[14:]

        seq_ctrl = (self.dot11_seq & 0xFFF) << 4
        self.dot11_seq = (self.dot11_seq + 1) & 0xFFF
        mac_hdr = (
            struct.pack("<HH", 0x0008, 0)
            + dst_mac
            + self.self_mac
            + AWDL_BSSID
            + struct.pack("<H", seq_ctrl)
        )
        is_mcast = (dst_mac[0] & 0x01) != 0
        hdr = RADIOTAP_TX_HDR if is_mcast else self.tx_rate_hdr
        return hdr + mac_hdr + llc_snap, is_mcast

    def pin_neighbor(self, mac_bytes):
        mac_str = ":".join(f"{b:02x}" for b in mac_bytes)
        if mac_str in self.pinned_macs or mac_bytes == self.self_mac:
            return
        ll = eui64_ll_str(mac_bytes)
        res = subprocess.run(
            [
                "ip",
                "-6",
                "neigh",
                "replace",
                ll,
                "lladdr",
                mac_str,
                "dev",
                self.awdl_if,
                "nud",
                "permanent",
            ],
            capture_output=True,
        )
        if res.returncode == 0:
            self.pinned_macs.add(mac_str)

    def update_election(self):
        now = time.time()
        best_mac = self.self_mac
        best_metric = self.self_metric
        best_sync = self.self_mac
        best_dist = 0
        for mac_str, pr in list(self.peers.items()):
            if now - pr["last_seen"] > 15.0:
                continue
            if pr["rssi"] < self.rssi_threshold:
                continue
            if pr["top_metric"] > best_metric and pr["dist_top"] < 8:
                try:
                    best_mac = bytes.fromhex(pr["top_master"].replace(":", ""))
                    best_sync = bytes.fromhex(mac_str.replace(":", ""))
                    best_metric = pr["top_metric"]
                    best_dist = pr["dist_top"] + 1
                except ValueError:
                    pass
        self.master_mac = best_mac
        self.sync_mac = best_sync
        self.master_metric = best_metric
        self.distance = best_dist

    def heartbeat_stale(self):
        """True once the heartbeat file is older than its timeout. omdrop-core's
        tick hook touches it every interval; if the supervisor dies without a
        stop, the daemon ends itself, and its unit's ExecStopPost releases the
        session's Wi-Fi settings."""
        if not self.heartbeat:
            return False
        try:
            age = time.time() - os.stat(self.heartbeat).st_mtime
        except OSError:
            return True
        return age > self.heartbeat_timeout

    def write_peers_files(self):
        now = time.time()
        active = {
            k: v for k, v in self.peers.items() if now - v["last_seen"] <= 30.0
        }
        self.put_file("peers.json", json.dumps(active).encode())

        # Also write binary awdl_advertisers-compatible file so awdl-peers.py works directly!
        nodes = bytearray()
        for pr in sorted(active.values(), key=lambda x: -x["rssi"])[:16]:
            node = bytearray(60)
            struct.pack_into(
                "<IHbbHHHHHHII",
                node,
                0,
                1,
                pr.get("aw_counter", 0) & 0xFFFF,
                max(-128, min(127, int(pr.get("rssi", -60)))),
                max(-128, min(127, int(pr.get("last_rssi", -60)))),
                0,
                0,
                pr.get("period_tu", 110),
                pr.get("aw_period", 16),
                pr.get("aw_cmn", 16),
                pr.get("aw_ext", 16),
                pr.get("self_metric", 100),
                pr.get("top_metric", 100),
            )
            addr_b = bytes.fromhex(pr["addr"].replace(":", ""))
            top_b = bytes.fromhex(pr["top_master"].replace(":", ""))
            node[28:34] = addr_b
            node[34:40] = top_b
            node[40] = min(255, int(pr.get("dist_top", 0)))
            nodes.extend(node)
        hdr = struct.pack("<HH", 0, len(nodes))
        self.put_file("advertisers.bin", hdr + bytes(nodes))

    def put_file(self, name, data):
        """Replace run_dir/name atomically, through a fresh mkstemp name: the
        run directory is shared with omdrop-core, which asks backends never to
        write by a fixed name (backend-contract.md)."""
        try:
            fd, tmp = tempfile.mkstemp(prefix=f".{name}.", dir=self.run_dir)
        except OSError:
            return
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.chmod(tmp, 0o644)
            os.replace(tmp, os.path.join(self.run_dir, name))
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def handle_rx_action(self, src_mac, rssi, body):
        if len(body) < 16 or body[:5] != b"\x7f\x00\x17\xf2\x08":
            return
        self.rx_action_cnt += 1
        src_str = ":".join(f"{b:02x}" for b in src_mac)
        pr = self.peers.get(
            src_str,
            {
                "addr": src_str,
                "top_master": src_str,
                "rssi": rssi,
                "last_rssi": rssi,
                "aw_counter": 0,
                "period_tu": 110,
                "aw_period": 16,
                "aw_cmn": 16,
                "aw_ext": 16,
                "self_metric": 100,
                "top_metric": 100,
                "dist_top": 0,
                "last_seen": time.time(),
            },
        )
        pr["last_rssi"] = pr["rssi"]
        pr["rssi"] = rssi
        pr["last_seen"] = time.time()

        off = 16
        while off + 3 <= len(body):
            t = body[off]
            l = struct.unpack_from("<H", body, off + 1)[0]
            off += 3
            if off + l > len(body):
                break
            v = body[off : off + l]
            off += l
            if t == 4 and len(v) >= 34:  # Sync Params
                tx_down_tu = struct.unpack_from("<H", v, 1)[0]
                pr["aw_period"] = struct.unpack_from("<H", v, 5)[0]
                pr["period_tu"] = struct.unpack_from("<H", v, 7)[0]
                pr["aw_ext"] = struct.unpack_from("<H", v, 11)[0]
                pr["aw_cmn"] = struct.unpack_from("<H", v, 13)[0]
                aw_ctr = struct.unpack_from("<H", v, 29)[0]
                pr["aw_counter"] = aw_ctr
                pr["tx_down_tu"] = tx_down_tu
                if len(v) >= 71:
                    pr["chanseq_legacy"] = v[33:71].hex()
                    self.peer_slots[src_mac] = self.on_channel_slots(v[39:71])
            elif t == 18 and len(v) >= 38:
                pr["chanseq_opclass"] = v[:38].hex()
            elif t == 5 and len(v) >= 19:  # Election v1
                pr["dist_top"] = v[3]
                pr["top_master"] = ":".join(f"{b:02x}" for b in v[5:11])
                pr["top_metric"], pr["self_metric"] = struct.unpack_from("<II", v, 11)
            elif t == 24 and len(v) >= 28:  # Election v2
                pr["top_master"] = ":".join(f"{b:02x}" for b in v[0:6])
                pr["dist_top"] = struct.unpack_from("<I", v, 16)[0]
                pr["top_metric"], pr["self_metric"] = struct.unpack_from("<II", v, 20)

        self.peers[src_str] = pr
        self.pin_neighbor(src_mac)
        self.update_election()
        if "tx_down_tu" in pr:
            eaw_tu = self.aw_period_tu * self.presence_mode
            rem_tu = min(eaw_tu, max(0, pr["tx_down_tu"]))
            peer_t0 = self.now_us() - ((eaw_tu - rem_tu) << 10)
            peer_aw = pr["aw_counter"] & 0xFFFC
            self.peer_clocks[src_mac] = (peer_t0, peer_aw)
            if self.sync_mac == src_mac:
                self.t0_us = peer_t0
                self.sync_aw_base = peer_aw
        self.write_peers_files()

        # Peer is guaranteed to be dwelling on our channel right now:
        # immediately flush any queued unicast frames and emit our MIF.
        now_m = time.monotonic()
        self.peer_last_rx[src_mac] = now_m
        if hasattr(self, "raw_sock") and self.raw_sock is not None:
            if src_mac in self.tx_queue:
                self.flush_tx_queue(self.raw_sock)
            if (now_m - self.last_reactive_tx) >= 0.045:
                self.last_reactive_tx = now_m
                try:
                    self.raw_sock.send(self.build_action_frame(subtype=3))
                    self.tx_action_cnt += 1
                except OSError:
                    pass

        # Every action frame, for airdrop-send.py --af-log and diagnostics.
        # Off unless $OMDROP_CONF/af-log is 1: busy Apple devices send several
        # a second, and /run is RAM. Even then capped at AF_LOG_MAX, keeping
        # the previous file as af.log.1.
        if self.af_log:
            af_log = os.path.join(self.run_dir, "af.log")
            try:
                if os.path.getsize(af_log) > AF_LOG_MAX:
                    os.replace(af_log, af_log + ".1")
            except OSError:
                pass
            try:
                freq = chan_to_freq(self.active_chan)
                with open(af_log, "a") as f:
                    f.write(f"{time.time():.6f} {freq} {src_str} {body.hex()}\n")
            except OSError:
                pass

    def answer_addba(self, peer_mac, body):
        # A peer opening a data path to us first asks for a Block Ack session,
        # and Apple's AWDL stack drops the data if that is refused. wl.ko cannot
        # send BlockAcks for a station it is not associated with, so accept and
        # let the peer retransmit what it thinks was lost: every MPDU still
        # reaches radiotap0, and handle_rx_packet drops the duplicates.
        # addba-status=37 refuses instead.
        if len(body) < 9:
            return
        token = body[2]
        params = struct.unpack_from("<H", body, 3)[0]
        seq_ctrl = (self.dot11_seq & 0xFFF) << 4
        self.dot11_seq = (self.dot11_seq + 1) & 0xFFF
        frame = (
            RADIOTAP_TX_HDR
            + struct.pack("<HH", 0x00D0, 0)
            + peer_mac
            + self.self_mac
            + AWDL_BSSID
            + struct.pack("<H", seq_ctrl)
            + bytes([3, 1, token])
            + struct.pack("<HHH", self.addba_status, params, 0)
        )
        self.pin_neighbor(peer_mac)
        try:
            self.raw_sock.send(frame)
        except OSError:
            pass

    def is_duplicate(self, ta, tid, seq_ctrl, retry):
        # 802.11 duplicate detection: a frame is a duplicate only if it has
        # the Retry bit and repeats the last sequence number seen for that
        # (TA, TID). Apple restarts sequence numbers with every new data
        # path, so remembering older numbers drops fresh frames.
        # Block Ack retransmissions arrive out of order, so a retry is checked
        # against the recent window of sequence numbers, not just the last one.
        key = (ta, tid)
        recent = self.rx_seqs.setdefault(key, collections.deque(maxlen=128))
        dup = retry and seq_ctrl in recent
        if not dup:
            recent.append(seq_ctrl)
        return dup

    def handle_rx_packet(self, pkt, tun_fd):
        if len(pkt) < 32:
            return
        rtap_len = struct.unpack_from("<H", pkt, 2)[0]
        if rtap_len < 8 or len(pkt) < rtap_len + 24:
            return

        flags = 0
        rssi = -55
        if rtap_len == 43:  # wl_radiotap_legacy_t
            flags = pkt[24]
            rssi = struct.unpack_from("<b", pkt, 30)[0]
        elif rtap_len in (28, 44):  # wl_radiotap_ht_t / wl_radiotap_vht_t
            flags = pkt[16]
            rssi = struct.unpack_from("<b", pkt, 22)[0]

        if flags & 0x40:  # IEEE80211_RADIOTAP_F_BADFCS
            return

        end = len(pkt) - 4 if (flags & 0x10) else len(pkt)
        if end <= rtap_len + 24:
            return
        dot11 = pkt[rtap_len:end]

        fc = struct.unpack_from("<H", dot11, 0)[0]
        addr1 = dot11[4:10]
        addr2 = dot11[10:16]
        addr3 = dot11[16:22]

        if addr2 == self.self_mac:
            return

        if addr3 == AWDL_BSSID:
            self.peer_last_rx[addr2] = time.monotonic()
            if addr2 in self.tx_queue and hasattr(self, "raw_sock") and self.raw_sock is not None:
                self.flush_tx_queue(self.raw_sock)

        ftype_stype = fc & 0x00FF
        if ftype_stype == 0x00D0:  # Action frame
            if addr1 == self.self_mac and addr3 == AWDL_BSSID and dot11[24:26] == b"\x03\x00":
                self.answer_addba(addr2, dot11[24:])
                return
            if addr3 == AWDL_BSSID or dot11[24:29] == b"\x7f\x00\x17\xf2\x08":
                self.handle_rx_action(addr2, rssi, dot11[24:])
            return

        if (fc & 0x000C) == 0x0008 and (fc & 0x0300) == 0:  # IBSS/AWDL Data frame
            is_qos = (fc & 0x0080) != 0
            hdr_len = 24
            is_amsdu = False
            if is_qos:
                if len(dot11) < 26:
                    return
                qosc = struct.unpack_from("<H", dot11, 24)[0]
                is_amsdu = (qosc & 0x0080) != 0
                hdr_len = 30 if (fc & 0x8000) else 26
            if len(dot11) <= hdr_len:
                return
            if (addr1[0] & 0x01) == 0 and addr1 != self.self_mac:
                return
            tid = (struct.unpack_from("<H", dot11, 24)[0] & 0x0F) if is_qos else 16
            if (addr1[0] & 0x01) == 0 and self.is_duplicate(
                addr2, tid, struct.unpack_from("<H", dot11, 22)[0], bool(fc & 0x0800)
            ):
                return
            body = dot11[hdr_len:]
            if is_amsdu:
                off = 0
                while off + 14 <= len(body):
                    dst_a = body[off : off + 6]
                    src_a = body[off + 6 : off + 12]
                    len_a = struct.unpack_from("!H", body, off + 12)[0]
                    off += 14
                    if len_a < 16 or off + len_a > len(body):
                        break
                    sub = body[off : off + len_a]
                    off += len_a
                    pad = (4 - ((14 + len_a) % 4)) % 4
                    off += pad
                    if sub[:10] == AWDL_SNAP_HDR:
                        ethertype = sub[14:16]
                        payload = sub[16:]
                        self.rx_data_cnt += 1
                        self.pin_neighbor(addr2)
                        try:
                            os.write(tun_fd, dst_a + src_a + ethertype + payload)
                        except OSError:
                            pass
            else:
                if len(body) < 16 or body[:10] != AWDL_SNAP_HDR:
                    return
                ethertype = body[14:16]
                payload = body[16:]
                self.rx_data_cnt += 1
                self.pin_neighbor(addr2)
                try:
                    os.write(tun_fd, addr1 + addr2 + ethertype + payload)
                except OSError:
                    pass

    def run(self):
        def _stop_handler(signum, frame):
            self.running = False

        signal.signal(signal.SIGTERM, _stop_handler)
        signal.signal(signal.SIGINT, _stop_handler)

        ensure_monitor_up(self.mon_if)
        self.ensure_own_amt()
        tun_fd = open_tap(self.awdl_if)
        subprocess.run(["ip", "link", "set", "dev", self.awdl_if, "up"], check=False)
        subprocess.run(["ip", "link", "set", "dev", self.awdl_if, "promisc", "on"], check=False)
        subprocess.run(["ip", "link", "set", "dev", self.awdl_if, "allmulticast", "on"], check=False)

        raw_sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
        try:
            raw_sock.setsockopt(socket.SOL_SOCKET, 33, 8 << 20)  # SO_RCVBUFFORCE
        except OSError:
            raw_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
        self._bpf = attach_awdl_filter(raw_sock)
        raw_sock.bind((self.mon_if, 0))
        raw_sock.setblocking(False)
        self.raw_sock = raw_sock
        self.write_peers_files()
        next_af = time.monotonic()
        next_chan_check = time.monotonic() + 5.0

        try:
            while self.running:
                now = time.monotonic()
                if now >= next_af:
                    # Emit PSF every tick (112 ms) and MIF every 2nd tick (224 ms)
                    subtype = 3 if (self.af_tick % 2 == 1) else 0
                    self.af_tick += 1
                    try:
                        raw_sock.send(self.build_action_frame(subtype=subtype))
                        self.tx_action_cnt += 1
                    except OSError:
                        pass
                    next_af = now + 0.112

                if now >= next_chan_check:
                    if self.heartbeat_stale():
                        print(f"no heartbeat in {self.heartbeat_timeout:.0f} s; exiting", flush=True)
                        break
                    self.active_chan = detect_active_channel(self.infra_if)
                    self.write_peers_files()
                    next_chan_check = now + 5.0

                self.flush_tx_queue(raw_sock)
                timeout = max(0.001, min(0.002 if self.tx_queue else 0.05, next_af - time.monotonic()))
                rlist, _, _ = select.select([tun_fd, raw_sock], [], [], timeout)

                if tun_fd in rlist:
                    while True:
                        try:
                            eth_pkt = os.read(tun_fd, 4096)
                            if not eth_pkt:
                                break
                            wrapped = self.wrap_data_frame(eth_pkt)
                            if wrapped:
                                pkt_bytes, is_mcast = wrapped
                                if is_mcast:
                                    raw_sock.send(pkt_bytes)
                                    raw_sock.send(pkt_bytes)
                                else:
                                    dst = eth_pkt[0:6]
                                    self.tx_queue.setdefault(dst, []).append((time.monotonic(), pkt_bytes))
                                    del self.tx_queue[dst][:-64]
                                self.tx_data_cnt += 1
                        except OSError as e:
                            if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                                break
                            break

                if raw_sock in rlist:
                    for _ in range(4096):
                        try:
                            pkt = raw_sock.recv(4096)
                            self.handle_rx_packet(pkt, tun_fd)
                        except OSError as e:
                            if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                                break
                            break
        finally:
            try:
                raw_sock.close()
            except Exception:
                pass
            try:
                os.close(tun_fd)
            except Exception:
                pass
            stop_monitor()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--iface", default="awdl0")
    ap.add_argument("--mon-iface", default="radiotap0")
    ap.add_argument("--run-dir", default="/run/awdl-discoverable")
    ap.add_argument("--port", type=int, default=8771)
    ap.add_argument("--flags", type=int, default=137)
    ap.add_argument("--heartbeat", default=None,
                    help="exit once this file has not been touched for --heartbeat-timeout seconds")
    ap.add_argument("--heartbeat-timeout", type=float, default=60.0)
    args = ap.parse_args()

    daemon = AwdlSoftMacDaemon(
        awdl_if=args.iface,
        mon_if=args.mon_iface,
        run_dir=args.run_dir,
        port=args.port,
        adv_flags=args.flags,
    )
    daemon.heartbeat = args.heartbeat
    daemon.heartbeat_timeout = args.heartbeat_timeout
    daemon.run()


if __name__ == "__main__":
    main()
