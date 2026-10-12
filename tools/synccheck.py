"""Compare our AWDL sync with a peer's, from frames on radiotap0.
usage: sudo python3 -I synccheck.py SECONDS PEER_MAC [ME_MAC]   (ME_MAC defaults to awdl0's)
Prints, per AWDL action frame (PSF/MIF) from PEER or us: host time, AF-header
phy/target tx times, Sync Params tx_counter (TU) and aw_seq. Then fits the
peer's AW clock (aw_seq vs host time) and reports, for each of our frames,
how far our advertised aw_seq/countdown is from the peer's at that moment."""
import socket, struct, sys, time
dur = float(sys.argv[1]); peer = bytes.fromhex(sys.argv[2].replace(":", ""))
me = bytes.fromhex((sys.argv[3] if len(sys.argv) > 3 else open("/sys/class/net/awdl0/address").read().strip()).replace(":", ""))
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3)); s.bind(("radiotap0", 0)); s.settimeout(0.5)
rows = []; end = time.monotonic() + dur
while time.monotonic() < end:
    try: p = s.recv(4096)
    except socket.timeout: continue
    t = time.monotonic()
    L = struct.unpack_from("<H", p, 2)[0]; d = p[L:]
    if len(d) < 40 or d[0] != 0xd0 or d[24:29] != b"\x7f\x00\x17\xf2\x08": continue
    ta = d[10:16]
    if ta not in (peer, me): continue
    sub = d[30]; phy, tgt = struct.unpack_from("<II", d, 32)
    off = 40; aw = cnt = None; per = None
    while off + 3 <= len(d):
        ty = d[off]; ln = struct.unpack_from("<H", d, off + 1)[0]; v = d[off+3:off+3+ln]; off += 3 + ln
        if ty == 4 and len(v) >= 31:
            cnt = struct.unpack_from("<H", v, 1)[0]; per = struct.unpack_from("<H", v, 5)[0]
            aw = struct.unpack_from("<H", v, 29)[0]
    if aw is None: continue
    rows.append((t, "PEER" if ta == peer else "ME", sub, phy, tgt, cnt, aw, per))
if not rows: sys.exit("no frames")
t0 = rows[0][0]
for t, w, sub, phy, tgt, cnt, aw, per in rows:
    print(f"{(t-t0)*1000:9.1f}ms {w:4} sub={sub} phy-tgt={(phy-tgt)&0xffffffff:6} tx_counter={cnt:4} aw_seq={aw:5} aw_period={per}")
# Peer clock: AW index as a continuous number = aw_seq + fraction elapsed in the current AW.
P = [r for r in rows if r[1] == "PEER"]; M = [r for r in rows if r[1] == "ME"]
if len(P) < 2: sys.exit("too few peer frames")
TU = 1024e-6
def peer_aw_at(t):
    # Use the nearest peer frame; tx_counter = TUs until next AW (hypothesis A).
    r = min(P, key=lambda r: abs(r[0] - t)); per = r[7] or 16
    return r[6] + (per - r[5]) / per + (t - r[0]) / (per * TU)
# Self-consistency of hypothesis A on the peer itself
errs = [peer_aw_at(r[0]) - (r[6] + (r[7] - r[5]) / r[7]) for r in P[1:]]
print(f"\npeer frames {len(P)}, ours {len(M)}")
span = (P[-1][0] - P[0][0]); daw = (P[-1][6] - P[0][6]) & 0xffff
print(f"peer aw_seq rate: {daw} AWs in {span:.2f}s = {daw/span if span else 0:.1f}/s (16 TU AW = {1/(16*TU):.1f}/s)")
print("peer tx_counter range:", min(r[5] for r in P), "-", max(r[5] for r in P))
for r in M[:15]:
    pa = peer_aw_at(r[0]); ours = r[6] + (r[7] - r[5]) / r[7]
    print(f"ME @{(r[0]-t0)*1000:8.1f}ms ours={ours:9.2f} peer={pa:9.2f} diff={ours-pa:+9.2f} AW")
