"""The radio hooks omdrop-core runs (core/docs/backend-contract.md)."""
import importlib.util
import json
import os
import re
import subprocess
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
USERSPACE = ROOT / "userspace"
RADIO = USERSPACE / "radio"
HOOKS = ["probe", "up", "tick", "down", "peers", "diag"]
LIBRARIES = [USERSPACE / "bcm4360-radio.sh", USERSPACE / "bcm4360-hook.sh"]
# The run-directory files core owns; a backend must never write them.
CORE_FILES = ["log", "until", "reason", "rx_proven", "rx_base", "supervisor", "pids",
              "supervisor.token", "start.lock", "window.lock", "hook.pgid", "announce",
              "mdns.log", "ble.log", "peers.log"]
# Core's environment for hooks: nothing else.
HOOK_ENV = {"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8", "OMDROP_CONF": "/nonexistent",
            "OMDROP_RUN_DIR": "/nonexistent", "OMDROP_RADIO_HOOKS": "1"}


def run_hook(name, *args, conf=None):
    env = dict(HOOK_ENV, OMDROP_CONF=str(conf) if conf else HOOK_ENV["OMDROP_CONF"])
    return subprocess.run([RADIO / name, *args], capture_output=True, text=True, timeout=10,
                          env=env, cwd="/", stdin=subprocess.DEVNULL)


class SourceTests(unittest.TestCase):
    def test_every_hook_exists_executable_and_parses(self):
        for name in HOOKS:
            with self.subTest(hook=name):
                path = RADIO / name
                self.assertTrue(os.access(path, os.X_OK), f"{path} is not executable")
                result = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
        for path in [*LIBRARIES, USERSPACE / "bcm4360-release"]:
            with self.subTest(path=path.name):
                result = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_no_hook_writes_cores_files(self):
        sources = [RADIO / n for n in HOOKS] + LIBRARIES + [USERSPACE / "bcm4360-release",
                                                            USERSPACE / "bcm4360-awdl-daemon.py"]
        names = "|".join(re.escape(f) for f in CORE_FILES)
        # A shell write ("> $RUN/until", put_state until) or a Python join of the name.
        pattern = re.compile(rf'(>>?\s*"?\$RUN/({names})\b|put_state\s+({names})\b|'
                             rf'run_dir,\s*"({names})")')
        for path in sources:
            with self.subTest(path=path.name):
                self.assertIsNone(pattern.search(path.read_text()))

    def test_the_package_installs_every_hook(self):
        pkgbuild = (ROOT / "PKGBUILD").read_text()
        for name in HOOKS:
            with self.subTest(hook=name):
                self.assertIn(f"userspace/radio/{name}", pkgbuild)


class ProbeTests(unittest.TestCase):
    def test_probe_answers_the_contract_without_root(self):
        started = time.monotonic()
        result = run_hook("probe", "--json")
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["backend"], "bcm4360")
        self.assertEqual(answer["hooks"], 1)
        self.assertIsInstance(answer["hardware"], bool)
        self.assertRegex(answer["contract"], r"^\d+\.\d+\.\d+$")
        for item in answer["missing"]:
            self.assertEqual(set(item), {"id", "say"})
            self.assertNotIn(item["id"], {"driver", "library", "service"})

    def test_probe_without_json_is_usage(self):
        self.assertEqual(run_hook("probe").returncode, 2)

    def test_the_channel_sentence_follows_the_configured_frequency(self):
        with tempfile.TemporaryDirectory() as conf:
            Path(conf, "awdl-freq").write_text("5220\n")
            harness = (f'IF=awdl0 RUN=/nonexistent CONF={conf}; log(){{ :; }}\n'
                       f'. {USERSPACE / "bcm4360-radio.sh"}\n'
                       'echo "$AWDL_CHANNEL|$CHANNEL_SAY"')
            out = subprocess.run(["bash", "-c", harness], capture_output=True, text=True).stdout
        self.assertEqual(out.strip(),
                         "44|AirDrop on this Mac needs Wi-Fi connected to a network on channel 44.")


class ArgumentTests(unittest.TestCase):
    """Core validates, and the hooks validate again (defence in depth)."""

    BAD = {
        "up": [["x"]],
        "tick": [[], ["0"], ["01"], ["-1"], ["1", "2"], ["12345678901234567890"]],
        "down": [[], ["bogus"], ["stopped", "x"]],
        "peers": [["x"]],
        "diag": [[], ["601"], ["01"], ["-1"]],
    }

    def test_bad_arguments_exit_2(self):
        for name, cases in self.BAD.items():
            for args in cases:
                with self.subTest(hook=name, args=args):
                    result = run_hook(name, *args)
                    self.assertEqual(result.returncode, 2, result.stderr)

    @unittest.skipIf(os.geteuid() == 0, "checks the non-root refusal")
    def test_privileged_hooks_refuse_without_root(self):
        for name, args in [("up", []), ("tick", ["1"]), ("down", ["stopped"])]:
            with self.subTest(hook=name):
                result = run_hook(name, *args)
                self.assertEqual(result.returncode, 2)
                self.assertIn("needs root", result.stderr)

    def test_diag_zero_seconds_returns_at_once(self):
        result = run_hook("diag", "0")
        self.assertEqual(result.returncode, 0, result.stderr)


class UpOutputTests(unittest.TestCase):
    def test_the_announce_settings_are_valid_and_in_range(self):
        source = (RADIO / "up").read_text()
        line = re.search(r"printf '(\{\"announce\".*\})\\n'", source)
        self.assertIsNotNone(line)
        an = json.loads(line.group(1))["announce"]
        self.assertTrue(1 <= an["count"] <= 256)
        self.assertTrue(1000 <= an["interval_us"] <= 1000000)
        self.assertTrue(1 <= an["period_s"] <= 60)
        self.assertIsInstance(an["plain"], bool)


class HeartbeatTests(unittest.TestCase):
    """The daemon ends itself when core's ticks stop, so its unit's
    ExecStopPost releases the Wi-Fi pin even if core's supervisor was killed."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "daemon", USERSPACE / "bcm4360-awdl-daemon.py")
        import sys
        sys.path.insert(0, str(USERSPACE))
        try:
            cls.module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.module)
        finally:
            sys.path.remove(str(USERSPACE))
        cls.stale = staticmethod(cls.module.AwdlSoftMacDaemon.heartbeat_stale)

    def test_no_heartbeat_file_configured_is_never_stale(self):
        self.assertFalse(self.stale(types.SimpleNamespace(heartbeat=None, heartbeat_timeout=1)))

    def test_fresh_old_and_missing_heartbeats(self):
        with tempfile.TemporaryDirectory() as d:
            beat = Path(d, "beat")
            beat.write_text("")
            self.assertFalse(self.stale(types.SimpleNamespace(heartbeat=str(beat), heartbeat_timeout=60)))
            old = time.time() - 120
            os.utime(beat, (old, old))
            self.assertTrue(self.stale(types.SimpleNamespace(heartbeat=str(beat), heartbeat_timeout=60)))
            beat.unlink()
            self.assertTrue(self.stale(types.SimpleNamespace(heartbeat=str(beat), heartbeat_timeout=60)))


if __name__ == "__main__":
    unittest.main()


class BlobCheckTests(unittest.TestCase):
    """apply.sh patches only a blob it was tested with: the patch uses fixed
    offsets into the blob's private structures."""

    def apply_sh(self):
        return (ROOT / "wl" / "apply.sh").read_text()

    def test_tested_blobs_are_full_sha256s(self):
        listed = re.search(r"^tested=\(([^)]*)\)", self.apply_sh(), re.M)
        self.assertIsNotNone(listed)
        sums = listed.group(1).split()
        self.assertTrue(sums)
        for s in sums:
            self.assertRegex(s, r"^[0-9a-f]{64}$")

    def test_an_untested_blob_is_refused_not_warned_about(self):
        source = self.apply_sh()
        self.assertNotIn("building anyway", source)
        start = source.index("tested=(")
        fragment = source[start:source.index("\n", start)] + "\n"
        start = source.index("is_stock() {")
        fragment += source[start:source.index("\n}\n", start) + 3]
        with tempfile.TemporaryDirectory() as d:
            blob = Path(d, "wlc_hybrid.o_shipped")
            blob.write_bytes(b"not broadcom's blob")
            result = subprocess.run(["bash", "-c", f"{fragment}\nis_stock {blob}"],
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        refusal = source[source.index('if ! is_stock "$blob"; then'):]
        self.assertIn("exit 1", refusal[:refusal.index("\nfi\n")])


class BoundedLogTests(unittest.TestCase):
    """/run is RAM, and a window can stay open for days."""

    def test_cap_log_keeps_the_last_256_kib_past_1_mib(self):
        with tempfile.TemporaryDirectory() as run:
            log = Path(run, "awdld.log")
            data = os.urandom(1536 * 1024)
            log.write_bytes(data)
            harness = (f'IF=awdl0 RUN={run} CONF=/nonexistent; log(){{ :; }}\n'
                       f'. {USERSPACE / "bcm4360-radio.sh"}\ncap_log awdld.log')
            subprocess.run(["bash", "-c", harness], check=True)
            self.assertEqual(log.read_bytes(), data[-262144:])
            self.assertEqual(sorted(p.name for p in Path(run).iterdir()), ["awdld.log"])

    def test_cap_log_leaves_a_small_log_and_a_link_alone(self):
        with tempfile.TemporaryDirectory() as run:
            Path(run, "small.log").write_bytes(b"x" * 1000)
            target = Path(run, "target")
            target.write_bytes(b"y" * (2 << 20))
            Path(run, "link.log").symlink_to(target)
            harness = (f'IF=awdl0 RUN={run} CONF=/nonexistent; log(){{ :; }}\n'
                       f'. {USERSPACE / "bcm4360-radio.sh"}\ncap_log small.log; cap_log link.log')
            subprocess.run(["bash", "-c", harness], check=True)
            self.assertEqual(Path(run, "small.log").stat().st_size, 1000)
            self.assertEqual(target.stat().st_size, 2 << 20)

    def test_up_resets_and_tick_caps_the_daemon_log(self):
        self.assertIn('put_state awdld.log ""', (RADIO / "up").read_text())
        self.assertIn("cap_log awdld.log", (RADIO / "tick").read_text())
        self.assertIn("af_log_tidy", (RADIO / "up").read_text())
        self.assertIn("af_log_tidy", (USERSPACE / "omdrop-discoverable").read_text())

    def test_a_stale_action_frame_log_goes_unless_enabled(self):
        for enabled, kept in (("0", False), ("1", True)):
            with self.subTest(enabled=enabled), tempfile.TemporaryDirectory() as d:
                run, conf = Path(d, "run"), Path(d, "conf")
                run.mkdir(); conf.mkdir()
                Path(conf, "af-log").write_text(enabled + "\n")
                Path(run, "af.log").write_text("old\n")
                harness = (f'IF=awdl0 RUN={run} CONF={conf}; log(){{ :; }}\n'
                           f'. {USERSPACE / "bcm4360-radio.sh"}\naf_log_tidy')
                subprocess.run(["bash", "-c", harness], check=True)
                self.assertEqual(Path(run, "af.log").exists(), kept)

    def test_the_action_frame_log_is_off_unless_asked_for(self):
        source = (USERSPACE / "bcm4360-awdl-daemon.py").read_text()
        self.assertIn('self.af_log = ident.knob("af-log", "0") == "1"', source)
        self.assertIn("if self.af_log:", source)


class ProcEntryTests(unittest.TestCase):
    def test_brcm_awdl0_is_root_only(self):
        # It shows the hardware address table, so peers' MAC addresses.
        patch = (ROOT / "wl" / "wl_linux.patch").read_text()
        self.assertIn("proc_create_data(tmp_awdl, 0600,", patch)
