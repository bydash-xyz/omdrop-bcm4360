"""Summarise AWDL traffic on radiotap0: frames for the AWDL BSSID or to/from
us, counted by (subtype, addr1, addr2, addr3), with one sample each.
usage: sudo python3 -I sniff.py [SECONDS]"""
import socket, struct, sys, time, collections
dur=float(sys.argv[1]) if len(sys.argv)>1 else 15
s=socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3)); s.bind(("radiotap0",0)); s.settimeout(0.5)
me=bytes.fromhex(open("/sys/class/net/awdl0/address").read().strip().replace(":",""))
c=collections.Counter(); rl=collections.Counter(); samples={}
end=time.time()+dur; n=0
mac=lambda b:":".join(f"{x:02x}" for x in b)
while time.time()<end:
    try: p=s.recv(4096)
    except socket.timeout: continue
    n+=1
    rl[struct.unpack_from("<H",p,2)[0]]+=1
    L=struct.unpack_from("<H",p,2)[0]; d=p[L:]
    if len(d)<22: continue
    fc=struct.unpack_from("<H",d,0)[0]; a1,a2,a3=d[4:10],d[10:16],d[16:22]
    awdl = a3==bytes.fromhex("002500ff9473") or me in (a1,a2)
    if not awdl: continue
    k=(hex(fc&0xff), mac(a1), mac(a2), mac(a3))
    c[k]+=1
    if k not in samples: samples[k]=d[:80].hex()
print("total pkts",n,"rtap lens",dict(rl))
for k,v in c.most_common(40): print(v,k, samples[k][:120])
