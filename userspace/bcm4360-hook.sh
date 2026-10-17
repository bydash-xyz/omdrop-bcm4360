# shellcheck shell=bash
# The prelude every radio hook in radio/ sources (omdrop-core's
# docs/backend-contract.md). The caller sets LIB from its own realpath.

IF=awdl0
CONF=${OMDROP_CONF:-/etc/omdrop}
# As root, only the contract's fixed run directory: nothing a caller's
# environment says may move where root writes.
RUN=/run/awdl-discoverable
(( EUID == 0 )) || RUN=${OMDROP_RUN_DIR:-$RUN}
HEARTBEAT=$RUN/bcm4360.heartbeat

# stderr is the log: core timestamps each line and files it in $RUN/log. The
# last line of a failure is the sentence a person reads.
log(){ printf '%s\n' "$*" >&2; }
die(){ local rc=$1; shift; log "$*"; exit "$rc"; }
need_root(){ (( EUID == 0 )) || die 2 "the $1 hook needs root"; }
need_run_dir(){
  [[ -d $RUN && ! -L $RUN && $(stat -c %u "$RUN") == 0 ]] \
    || die 3 "AirDrop's run directory isn't ready."
}

# shellcheck source=bcm4360-radio.sh
. "$LIB/bcm4360-radio.sh" || die 2 "cannot read $LIB/bcm4360-radio.sh"

daemon_active(){ systemctl is-active --quiet "$DAEMON_UNIT"; }
# Stopping the unit runs its ExecStopPost (bcm4360-release) too.
daemon_stop(){
  systemctl stop "$DAEMON_UNIT" 2>/dev/null
  systemctl reset-failed "$DAEMON_UNIT" 2>/dev/null
  return 0
}
# Monitor mode first: the daemon turns it off when it exits cleanly; after a
# crash nothing else would.
monitor_off(){ [[ -e /proc/brcm_monitor0 ]] && { echo 0 > /proc/brcm_monitor0; } 2>/dev/null; return 0; }
session_release(){ monitor_off; powersave_release; wifi_release; }
