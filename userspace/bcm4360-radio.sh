# shellcheck shell=bash
# The BCM4360 radio, shared by omdrop-discoverable (the plugin's helper
# contract) and the radio hooks in radio/ (omdrop-core's backend contract).
# Sourced, never run. The caller defines log() and sets LIB, CONF, IF and RUN.

BACKEND_VERSION=0.1.1
# The omdrop-awdl release whose helper contract this follows.
CONTRACT=0.9.1
# The transient unit the hooks run the AWDL daemon in. Its ExecStopPost undoes
# the session's Wi-Fi settings however the daemon ends, a crash included.
DAEMON_UNIT=omdrop-bcm4360-awdld.service
# The receiver's port and capability flags, as omdrop-core advertises them.
RECEIVER_PORT=8771
ADV_FLAGS=${AWDL_ADV_FLAGS:-137}

driver_loaded(){ [[ -d /sys/module/wl ]]; }
# The patched wl exposes this; the stock driver doesn't.
wl_patched(){ [[ -e /proc/brcm_awdl0 ]]; }

# The Wi-Fi interface wl drives, found by driver rather than by name.
wl_iface(){
  local dev drv
  for dev in /sys/class/net/*; do
    [[ ${dev##*/} == "$IF" || ${dev##*/} == radiotap0 ]] && continue
    drv=$(readlink "$dev/device/driver" 2>/dev/null) || continue
    [[ ${drv##*/} == wl ]] && { printf '%s\n' "${dev##*/}"; return 0; }
  done
  return 1
}

# BCM4360: PCI 14e4:43a0. BCM43224 (14e4:4353) is opt-in via $CONF/experimental-bcm43224.
bcm4360_present(){
  local d
  for d in /sys/bus/pci/devices/*; do
    [[ $(cat "$d/vendor" 2>/dev/null) == 0x14e4 ]] || continue
    case "$(cat "$d/device" 2>/dev/null)" in
      0x43a0) return 0 ;;
      0x4353) [[ -f "$CONF/experimental-bcm43224" ]] && return 0 ;;
    esac
  done
  return 1
}

awdl0_ready(){
  ip link show "$IF" >/dev/null 2>&1 || return 1
  ip -6 addr show dev "$IF" scope link 2>/dev/null | grep -q inet6 || return 1
  return 0
}

nudge_peers(){
  local ll
  for ll in $(ip -6 neigh show dev "$IF" 2>/dev/null | awk '/PERMANENT/{print $1}'); do
    ping -6 -c 1 -W 1 -I "$IF" "$ll" >/dev/null 2>&1 &
  done
}

# Make $RUN a directory only root can change before root writes in it (taken
# from omdrop-awdl's omdrop-broadcom.sh). Never follows a link in place of the
# directory; if anything in it is a link, not root's, or writable by others,
# takes group and other write away and removes those entries: contents others
# could have written are not trusted after a chmod. Run as root.
run_dir(){
  local bad
  # /run is root's, so a link in place of the directory is not ours to follow.
  if [[ -L $RUN ]]; then rm -f -- "$RUN" || return 1; fi
  mkdir -p -m 755 -- "$RUN" 2>/dev/null
  [[ -d $RUN && ! -L $RUN ]] || return 1
  bad=$(find "$RUN" -maxdepth 1 \( -type l -o ! -user "$EUID" -o -perm /022 \) -print -quit) \
    || return 1
  [[ -n $bad ]] || return 0
  [[ -O $RUN ]] || chown -h -- "$EUID" "$RUN" || return 1
  chmod go-w -- "$RUN" || return 1
  find "$RUN" -mindepth 1 -maxdepth 1 \( -type l -o ! -user "$EUID" -o -perm /022 \) \
    -exec rm -rf -- {} + || return 1
  log "repaired $RUN: took group and other write away, removed links and entries others owned or could write"
}
need_run_dir(){
  run_dir && return 0
  printf '%s\n' "$(date -u +%H:%M:%SZ) $RUN is not a directory only root can write, and could not be made one" >&2
  exit 3
}

# Write a file of ours into the run directory: a fresh mktemp name renamed into
# place, never a fixed name opened after rm -f (backend-contract.md).
put_state(){
  local name=$1 tmp
  tmp=$(mktemp "$RUN/.$name.XXXXXX") || return 1
  printf '%s\n' "$2" > "$tmp" && mv -f "$tmp" "$RUN/$name"
}

# cap_log <name>: keep a log of ours in $RUN to its last 256 KiB once it passes
# 1 MiB. /run is RAM, and a window can stay open for days. Rewritten in place,
# so a writer holding it open with O_APPEND (systemd, a child) carries on.
cap_log(){
  local f=$RUN/$1 tail
  [[ -f $f && ! -L $f ]] || return 0
  (( $(stat -c %s "$f" 2>/dev/null || echo 0) > 1048576 )) || return 0
  tail=$(mktemp "$RUN/.$1.XXXXXX") || return 0
  tail -c 262144 "$f" > "$tail" && cat "$tail" > "$f"
  rm -f "$tail"
}

# The action-frame log is opt-in ($CONF/af-log = 1). Without it, drop any left
# by a version that always wrote it: one afternoon near busy devices was 62 MB.
af_log_tidy(){
  [[ $(cat "$CONF/af-log" 2>/dev/null) == 1 ]] || rm -f -- "$RUN/af.log" "$RUN/af.log.1"
}

# ---- Session-scoped radio settings -----------------------------------------
# wl is single-channel: AWDL only works while the infra link sits on the
# AWDL 5 GHz channel (149 = 5745 MHz). A session pins the NetworkManager
# connection to an AP of the same SSID on that channel (in-memory only,
# --temporary) and releases it when it ends. Knobs: $CONF/awdl-freq (MHz,
# default 5745), $CONF/pin-wifi = 0 to disable pinning.
INFRA_IF=$(cat "$CONF/infra-iface" 2>/dev/null || wl_iface || echo wlan0)
AWDL_FREQ=$(cat "$CONF/awdl-freq" 2>/dev/null || echo 5745)
[[ $AWDL_FREQ =~ ^[1-9][0-9]{3}$ ]] || AWDL_FREQ=5745
# Present while a session holds power save off, so a power-tuning script can
# leave it alone instead of turning it back on mid-session.
PS_FLAG=/run/omdrop-wifi-powersave-off

freq_channel(){
  local f=$1
  if (( f >= 5000 )); then echo $(( (f - 5000) / 5 )); else echo $(( (f - 2407) / 5 )); fi
}
AWDL_CHANNEL=$(freq_channel "$AWDL_FREQ")
CHANNEL_SAY="AirDrop on this Mac needs Wi-Fi connected to a network on channel $AWDL_CHANNEL."

infra_freq(){ iw dev "$INFRA_IF" link 2>/dev/null | sed -n 's/^[[:space:]]*freq: \([0-9]*\).*/\1/p'; }
infra_bssid(){ iw dev "$INFRA_IF" link 2>/dev/null | sed -n 's/^Connected to \([0-9a-f:]*\).*/\1/p'; }
pin_enabled(){ [[ $(cat "$CONF/pin-wifi" 2>/dev/null || echo 1) != 0 ]]; }

# The best-signal AP of the connection's SSID on the AWDL channel, from a
# fresh scan (rescan=yes) or NetworkManager's cached one (no).
awdl_ap(){
  local ssid=$1 rescan=$2
  # -t escapes the colons inside a BSSID as \: -- swap them out before splitting.
  nmcli -t -f SSID,BSSID,FREQ,SIGNAL device wifi list ifname "$INFRA_IF" --rescan "$rescan" 2>/dev/null \
    | sed 's/\\:/-/g' \
    | awk -F: -v s="$ssid" -v f="$AWDL_FREQ MHz" '$1==s && $3==f {print $4, $2}' \
    | sort -rn | head -1 | awk '{print $2}' | tr - :
}

# Exit 0: pinned, already on the channel, or pinning is off or impossible
# (no NetworkManager, no connection). 1: no AP of this SSID on the channel.
wifi_pin(){
  pin_enabled || return 0
  command -v nmcli >/dev/null 2>&1 || return 0
  local conn ssid cur target
  conn=$(nmcli -g GENERAL.CONNECTION device show "$INFRA_IF" 2>/dev/null)
  [[ -n $conn ]] || { log "wifi pin: $INFRA_IF has no active connection"; return 0; }
  ssid=$(nmcli -g 802-11-wireless.ssid connection show "$conn" 2>/dev/null)
  cur=$(infra_bssid)
  if [[ $(infra_freq) == "$AWDL_FREQ" && -n $cur ]]; then
    target=$cur
  else
    target=$(awdl_ap "$ssid" yes)
  fi
  if [[ -z $target ]]; then
    log "wifi pin: no '$ssid' AP on $AWDL_FREQ MHz in range; AWDL needs one (staying on $(infra_freq) MHz)"
    return 1
  fi
  nmcli connection modify --temporary "$conn" 802-11-wireless.bssid "$target" 2>/dev/null || return 0
  put_state wifi-pin "$conn"
  if [[ $cur != "$target" ]]; then
    log "wifi pin: moving $conn from ${cur:-none} ($(infra_freq) MHz) to $target ($AWDL_FREQ MHz)"
    nmcli connection up "$conn" >/dev/null 2>&1 || log "wifi pin: reconnect to $target failed"
  else
    log "wifi pin: $conn held on $target ($AWDL_FREQ MHz)"
  fi
  return 0
}

wifi_release(){
  local conn
  conn=$(cat "$RUN/wifi-pin" 2>/dev/null) || return 0
  rm -f "$RUN/wifi-pin"
  [[ -n $conn ]] || return 0
  # Clearing the in-memory BSSID lets wpa_supplicant roam again; the current
  # association is left alone, so turning AirDrop off never drops Wi-Fi.
  nmcli connection modify --temporary "$conn" 802-11-wireless.bssid "" 2>/dev/null \
    && log "wifi pin: released $conn"
}

powersave_hold(){
  local cur
  cur=$(iw dev "$INFRA_IF" get power_save 2>/dev/null | awk '{print $NF}')
  [[ -f $RUN/powersave.saved ]] || put_state powersave.saved "${cur:-on}"
  : > "$PS_FLAG"
  iw dev "$INFRA_IF" set power_save off 2>/dev/null && log "wifi power save off for the session (was ${cur:-?})"
}

powersave_release(){
  local saved
  rm -f "$PS_FLAG"
  saved=$(cat "$RUN/powersave.saved" 2>/dev/null) || return 0
  rm -f "$RUN/powersave.saved"
  [[ $saved == on ]] && iw dev "$INFRA_IF" set power_save on 2>/dev/null && log "wifi power save restored (on)"
}

# Unprivileged and quick: both contracts give it 5 s. Changes nothing.
probe_json(){
  local hooks=$1 hardware=true missing=() freq conn ssid
  if ! bcm4360_present; then
    hardware=false
    missing+=('{"id":"hardware","say":"This computer has no Broadcom BCM4360 Wi-Fi card."}')
  elif ! driver_loaded; then
    missing+=('{"id":"wl","say":"The Broadcom wl driver (broadcom-wl-dkms) isn'"'"'t loaded."}')
  elif ! wl_patched; then
    missing+=('{"id":"wl-patch","say":"The wl driver lacks the AirDrop patch: run sudo /usr/lib/omdrop/wl/apply.sh, then reload wl."}')
  else
    freq=$(infra_freq)
    if [[ -z $freq ]]; then
      missing+=("{\"id\":\"radio\",\"say\":\"$CHANNEL_SAY\"}")
    elif [[ $freq != "$AWDL_FREQ" ]] && pin_enabled && command -v nmcli >/dev/null 2>&1; then
      # Off the channel: fine if the session can pin to an AP that is on it.
      # NetworkManager's cached scan only; a rescan would take too long.
      conn=$(nmcli -g GENERAL.CONNECTION device show "$INFRA_IF" 2>/dev/null)
      ssid=$(nmcli -g 802-11-wireless.ssid connection show "$conn" 2>/dev/null)
      [[ -n $(awdl_ap "$ssid" no) ]] || missing+=("{\"id\":\"radio\",\"say\":\"$CHANNEL_SAY\"}")
    elif [[ $freq != "$AWDL_FREQ" ]]; then
      missing+=("{\"id\":\"radio\",\"say\":\"$CHANNEL_SAY\"}")
    fi
  fi
  local items; items=$(IFS=,; echo "${missing[*]}")
  printf '{"backend":"bcm4360","version":"%s","contract":"%s",%s"hardware":%s,"missing":[%s]}\n' \
    "$BACKEND_VERSION" "$CONTRACT" "${hooks:+\"hooks\":$hooks,}" "$hardware" "$items"
}
