"""Capture a bulk TCP transfer from PEER on both sides of the daemon:
radiotap0 (what the radio delivered: 802.11 seq, retry, TCP seq/len) and
awdl0 (what the daemon passed to the kernel, plus our TCP ACKs). Writes one
line per frame to OUT; stops after SECONDS or 20 s of silence after data.
usage: sudo python3 -I bulkcap.py SECONDS PEER_MAC OUT"""
import socket, struct, sys, time, select
dur = float(sys.argv[1]); peer = bytes.fromhex(sys.argv[2].replace(":", "")); out = open(sys.argv[3], "w")
r = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3)); r.bind(("radiotap0", 0))
a = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3)); a.bind(("awdl0", 0))
t0 = time.monotonic(); end = t0 + dur; last = None
def tcp(p, off):
    if len(p) < off + 40 + 20 or p[off + 6] != 6: return None
    plen = struct.unpack_from("!H", p, off + 4)[0]; t = off + 40
    sp, dp, seq, ack = struct.unpack_from("!HHII", p, t); hl = (p[t + 12] >> 4) * 4
    return sp, dp, seq, ack, p[t + 13], plen - hl
while time.monotonic() < end:
    rl, _, _ = select.select([r, a], [], [], 0.5)
    for s in rl:
        p, addr = s.recvfrom(4096); now = time.monotonic() - t0
        if s is r:
            L = struct.unpack_from("<H", p, 2)[0]; d = p[L:]
            if len(d) < 30 or d[10:16] != peer or (d[0] & 0x0c) != 0x08: continue
            fl = p[16] if L in (28, 44) else p[24]
            fc = struct.unpack_from("<H", d, 0)[0]; sc = struct.unpack_from("<H", d, 22)[0]
            hdr = 26 if fc & 0x80 else 24; info = tcp(d, hdr + 16)  # Apple SNAP header is 16 bytes, then IPv6
            out.write(f"R {now:9.4f} seq={sc>>4:4} retry={int(bool(fc&0x800))} bad={int(bool(fl&0x40))} len={len(d)} tcp={info}\n")
            last = now
        else:
            if p[12:14] != b"\x86\xdd": continue
            info = tcp(p, 14)
            if info: out.write(f"{'O' if addr[2]==socket.PACKET_OUTGOING else 'A'} {now:9.4f} tcp={info}\n")
    if last and time.monotonic() - t0 - last > 20: break
out.close()
