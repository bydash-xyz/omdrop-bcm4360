"""Unit tests for bcm4360-awdl-daemon.py and wl patch additions."""
import importlib.util
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
USERSPACE = ROOT / "userspace"


def load_daemon_module():
    spec = importlib.util.spec_from_file_location(
        "bcm4360_awdl_daemon", USERSPACE / "bcm4360-awdl-daemon.py"
    )
    sys.path.insert(0, str(USERSPACE))
    try:
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(USERSPACE))


def make_stub_daemon(mod, active_chan=44):
    d = object.__new__(mod.AwdlSoftMacDaemon)
    d.self_mac = bytes.fromhex("021122334455")
    d.active_chan = active_chan
    d.aw_period_tu = 16
    d.presence_mode = 4
    d.t0_us = 0
    d.sync_aw_base = 0
    d.peer_slots = {}
    d.peer_clocks = {}
    d.peer_last_rx = {}
    return d


class ChannelAndKnobTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_daemon_module()

    def test_chan_to_freq(self):
        self.assertEqual(self.mod.chan_to_freq(6), 2437)
        self.assertEqual(self.mod.chan_to_freq(14), 2484)
        self.assertEqual(self.mod.chan_to_freq(44), 5220)
        self.assertEqual(self.mod.chan_to_freq(149), 5745)

    def test_build_chanseq_legacy_defaults_and_override(self):
        with tempfile.TemporaryDirectory() as conf:
            old_conf = self.mod.ident.CONF
            self.mod.ident.CONF = conf
            try:
                d = make_stub_daemon(self.mod, active_chan=44)
                seq44 = d.build_chanseq_legacy()
                self.assertEqual(seq44[6:8], bytes([0x1D, 46]))
                self.assertEqual(len(seq44), 6 + 32)

                d.active_chan = 149
                seq149 = d.build_chanseq_legacy()
                self.assertEqual(seq149[6:8], bytes([0x1D, 151]))

                Path(conf, "chanseq-legacy").write_text("172c\n")
                d.active_chan = 44
                forced = d.build_chanseq_legacy()
                self.assertEqual(forced[6:8], bytes.fromhex("172c"))
            finally:
                self.mod.ident.CONF = old_conf

    def test_build_chanseq_opclass_defaults_and_override(self):
        with tempfile.TemporaryDirectory() as conf:
            old_conf = self.mod.ident.CONF
            self.mod.ident.CONF = conf
            try:
                d = make_stub_daemon(self.mod, active_chan=44)
                self.assertEqual(d.build_chanseq_opclass()[6:8], bytes([44, 0x80]))

                d.active_chan = 6
                self.assertEqual(d.build_chanseq_opclass()[6:8], bytes([6, 0x51]))

                Path(conf, "opclass").write_text("73\n")
                d.active_chan = 44
                self.assertEqual(d.build_chanseq_opclass()[6:8], bytes([44, 0x73]))
            finally:
                self.mod.ident.CONF = old_conf


class PeerScheduleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_daemon_module()

    def test_unknown_schedule_sends_immediately(self):
        d = make_stub_daemon(self.mod)
        peer = bytes.fromhex("aa508ed9c9ce")
        self.assertTrue(d.peer_on_channel(peer, 0))

    def test_per_peer_clock_and_slot_guard_margins(self):
        d = make_stub_daemon(self.mod)
        peer = bytes.fromhex("aa508ed9c9ce")
        # Isolated on-channel slot 2 (AWs 8..11). EAW = 64 TU.
        d.peer_slots[peer] = {2}
        # Local clock sits in slot 0, while peer clock sits in slot 2.
        d.t0_us = 0
        d.sync_aw_base = 0
        d.peer_clocks[peer] = (0, 8)  # slot = (8 >> 2) & 15 == 2

        # 5 TU into EAW -> rem_tu = 59 > 64 - 12 (52): guarded entry
        self.assertFalse(d.peer_on_channel(peer, 5 << 10))
        # 20 TU into EAW -> rem_tu = 44: safely inside slot
        self.assertTrue(d.peer_on_channel(peer, 20 << 10))
        # 56 TU into EAW -> rem_tu = 8 < 10: guarded exit
        self.assertFalse(d.peer_on_channel(peer, 56 << 10))

        # When adjacent slots are also on-channel, edges are not guarded.
        d.peer_slots[peer] = {1, 2, 3}
        self.assertTrue(d.peer_on_channel(peer, 5 << 10))
        self.assertTrue(d.peer_on_channel(peer, 56 << 10))

    def test_recent_rx_fast_path_allows_tx(self):
        d = make_stub_daemon(self.mod)
        peer = bytes.fromhex("aa508ed9c9ce")
        d.peer_slots[peer] = {5}
        d.peer_clocks[peer] = (0, 0)  # slot 0 (off-channel)
        self.assertFalse(d.peer_on_channel(peer, 20 << 10))

        d.peer_last_rx[peer] = time.monotonic()
        self.assertTrue(d.peer_on_channel(peer, 20 << 10))


class AddressMatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_daemon_module()

    def test_ensure_own_amt_legacy_23(self):
        d = make_stub_daemon(self.mod)
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp, "brcm_awdl0")
            proc.write_text("addrmatch: legacy-23\n")
            d.ensure_own_amt(str(proc))
            self.assertEqual(proc.read_text(), "restore-own\n")

    def test_ensure_own_amt_writes_slot_63_when_missing(self):
        d = make_stub_daemon(self.mod)
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp, "brcm_awdl0")
            proc.write_text("tsf: 0x0\n")
            d.ensure_own_amt(str(proc))
            self.assertEqual(proc.read_text(), "amt 63 02:11:22:33:44:55 8008\n")

    def test_ensure_own_amt_noop_when_present(self):
        d = make_stub_daemon(self.mod)
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp, "brcm_awdl0")
            content = "amt[63]: 02:11:22:33:44:55 attr=0x8008 info=0x0000\n"
            proc.write_text(content)
            d.ensure_own_amt(str(proc))
            self.assertEqual(proc.read_text(), content)


class WlPatchTests(unittest.TestCase):
    def test_patch_sets_monitor_mtu_and_guards_legacy_corerev(self):
        patch = (ROOT / "wl" / "wl_linux.patch").read_text()
        self.assertTrue(patch.startswith("--- a/src/wl/sys/wl_linux.c\n+++ b/src/wl/sys/wl_linux.c\n"))
        self.assertIn("dev->mtu = 2304;", patch)
        self.assertIn("dev->max_mtu = 2304;", patch)
        self.assertIn("wl->pub->corerev < 40", patch)
        self.assertIn("wlc_set_mac(cfg)", patch)

    def test_blob_syms_unique_and_includes_wlc_set_mac(self):
        syms = [s for s in (ROOT / "wl" / "blob-syms.txt").read_text().splitlines() if s]
        self.assertEqual(len(syms), len(set(syms)))
        self.assertIn("wlc_set_mac", syms)


if __name__ == "__main__":
    unittest.main()
