"""Timeline of the frames exchanged with one AWDL peer, on radiotap0.
usage: sudo python3 -I timeline.py SECONDS PEER_MAC [ME_MAC]   (ME_MAC defaults to awdl0's)
Prints every frame from or to PEER, and our frames to others, except AWDL
broadcast action frames."""
import socket, struct, sys, time
dur=float(sys.argv[1]); peer=bytes.fromhex(sys.argv[2].replace(":",""))
me=bytes.fromhex((sys.argv[3] if len(sys.argv)>3 else open("/sys/class/net/awdl0/address").read().strip()).replace(":",""))
s=socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3)); s.bind(("radiotap0",0)); s.settimeout(0.5)
t0=time.time(); end=t0+dur
while time.time()<end:
    try: p=s.recv(4096)
    except socket.timeout: continue
    L=struct.unpack_from("<H",p,2)[0]; d=p[L:]
    if len(d)<24: continue
    fc=struct.unpack_from("<H",d,0)[0]; a1,a2=d[4:10],d[10:16]
    if peer not in (a1,a2) and a2!=me: continue
    st=fc&0xff
    if st==0xd0 and d[24]==0x7f and a1[0]&1: continue  # skip PSF/MIF bcasts
    who="PEER->" if a2==peer else ("ME->" if a2==me else a2.hex()+"->")
    print(f"{time.time()-t0:7.3f} {who}{a1.hex()} fc={fc:04x} len={len(d)} {d[24:60].hex()}", flush=True)
