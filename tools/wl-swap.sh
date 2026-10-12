#!/bin/bash
# usage: wl-swap.sh test KO | stock   (run as the desktop user, not under sudo)
# Reload wl with KO (insmod; the DKMS install is untouched) or the installed
# module, with Omdrop stopped around the reload and started again after.
# omdrop off/on must run as the user: under sudo its pkexec silently fails and
# the old radio session survives the reload. In test mode, falls back to the
# installed module if Wi-Fi isn't back in 90 s.
set -u
log() { echo "$(date +%T) $*"; }
O=~/.config/omarchy/plugins/netmojo.omdrop/bin/omdrop
gw=$(ip route show default | awk '{print $3; exit}')
up() { for i in $(seq 1 45); do ping -c1 -W1 "$gw" >/dev/null 2>&1 && return 0; sleep 2; done; return 1; }
[[ $EUID -ne 0 ]] || { echo "run as the desktop user" >&2; exit 1; }
$O off >/dev/null 2>&1
sudo modprobe -r wl || { log "rmmod failed"; exit 1; }
if [[ $1 == test ]]; then
  # modprobe -r also unloaded cfg80211; insmod doesn't load dependencies
  sudo modprobe cfg80211; sudo insmod "$2" || { log "insmod failed"; sudo modprobe wl; }
else sudo modprobe wl; fi
sudo systemctl restart wpa_supplicant
if up; then log "wifi up on $(cat /sys/module/wl/srcversion)"; $O on forever >/dev/null 2>&1; exit 0; fi
log "wifi not back; restoring installed module"
sudo modprobe -r wl; sudo modprobe wl; sudo systemctl restart wpa_supplicant
up && log "restored" || log "STILL DOWN"
exit 2
