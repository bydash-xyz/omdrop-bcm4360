#!/usr/bin/env python3
"""Dump / diff wl_cnt_t from the BCM4360 wl driver via SIOCDEVPRIVATE.
usage: sudo python3 -I wlcnt.py snap [iface] > a.json
       sudo python3 -I wlcnt.py watch SECONDS [iface]   # print counters that changed
Field names are parsed from the dkms wlioctl.h."""
import fcntl, json, re, socket, struct, sys, time, ctypes
HDR = "/usr/src/broadcom-wl-6.30.223.271/src/include/wlioctl.h"
NFIFO, NREINIT = 6, 6


def default_iface():
    """The Wi-Fi interface wl drives."""
    import os
    for name in sorted(os.listdir("/sys/class/net")):
        try:
            if os.path.basename(os.readlink(f"/sys/class/net/{name}/device/driver")) == "wl":
                return name
        except OSError:
            pass
    return "wlan0"
def fields():
    src = open(HDR, errors="replace").read()
    m = re.search(r"typedef struct \{([^}]*?)\} wl_cnt_t;", src, re.S)
    out = []
    for line in m.group(1).splitlines():
        line = re.sub(r"/\*.*?\*/|//.*", "", line).strip().rstrip(";")
        mm = re.match(r"(uint32|uint16|uint8|uint)\s+(\w+)(?:\[(\w+)\])?$", line)
        if not mm: continue
        n = 1
        if mm.group(3):
            g = mm.group(3); n = int(g) if g.isdigit() else {"NFIFO": NFIFO, "NREINITREASONCOUNT": NREINIT}.get(g, 1)
        out.append((mm.group(2), n, {"uint16":2,"uint8":1}.get(mm.group(1),4)))
    return out
def getvar(iface, name, ln=2048):
    buf = ctypes.create_string_buffer(name.encode() + b"\0", ln)
    # wl_ioctl_t: uint cmd; void *buf; uint len; uint8 set; uint used; uint needed
    ioc = struct.pack("@IPIBII", 262, ctypes.addressof(buf), ln, 0, 0, 0)
    ioc_buf = ctypes.create_string_buffer(ioc)
    ifr = struct.pack("16sP", iface.encode(), ctypes.addressof(ioc_buf))
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    fcntl.ioctl(s, 0x89F0, ifr)
    return buf.raw
def snap(iface):
    raw = getvar(iface, "counters")
    d, off = {}, 0
    for n, c, sz in fields():
        for k in range(c):
            if off + sz > len(raw): break
            d[n if c == 1 else f"{n}[{k}]"] = int.from_bytes(raw[off:off+sz], "little"); off += sz
    return d
if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "snap":
        print(json.dumps(snap(sys.argv[2] if len(sys.argv) > 2 else default_iface()), indent=0))
    elif cmd == "watch":
        sec = float(sys.argv[2]); ifc = sys.argv[3] if len(sys.argv) > 3 else default_iface()
        a = snap(ifc); time.sleep(sec); b = snap(ifc)
        for k in b:
            if k.startswith("_"): continue
            if b[k] != a[k]: print(f"{k:28s} +{(b[k]-a[k]) & 0xffffffff}")
