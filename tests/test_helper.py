import os
import json
import py_compile
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "userspace" / "omdrop-discoverable"
SHELL = [HELPER, ROOT / "userspace" / "awdl-up", ROOT / "userspace" / "bcm4360-release",
         *sorted((ROOT / "userspace").glob("*.sh")), *sorted((ROOT / "userspace" / "radio").iterdir()), *sorted((ROOT / "wl").glob("*.sh")),
         ROOT / "tools" / "wl-swap.sh"]
PYTHON = [*sorted((ROOT / "userspace").glob("*.py")), ROOT / "userspace" / "send-to-peer",
          *sorted((ROOT / "tools").glob("*.py")), *sorted((ROOT / "tests").glob("*.py"))]


class SourceTests(unittest.TestCase):
    def test_shell_scripts_parse(self):
        for path in SHELL:
            with self.subTest(path=path.name):
                result = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_python_compiles(self):
        with tempfile.TemporaryDirectory() as out:
            for path in PYTHON:
                with self.subTest(path=path.name):
                    py_compile.compile(str(path), cfile=str(Path(out) / "x.pyc"), doraise=True)


class ProbeTests(unittest.TestCase):
    # radio-backend.md: unprivileged, answers within 5 s, `backend` required.
    def test_probe_answers_the_contract(self):
        started = time.monotonic()
        result = subprocess.run([HELPER, "probe", "--json"], capture_output=True, text=True, timeout=5)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["backend"], "bcm4360")
        self.assertRegex(answer["version"], r"^\d+\.\d+\.\d+$")
        self.assertRegex(answer["contract"], r"^\d+\.\d+\.\d+$")
        self.assertIsInstance(answer["hardware"], bool)
        for item in answer["missing"]:
            self.assertEqual(set(item), {"id", "say"})
            # The plugin owns these IDs and acts on them.
            self.assertNotIn(item["id"], {"driver", "library", "service", "backend"})
        if not answer["hardware"]:
            self.assertEqual([i["id"] for i in answer["missing"]], ["hardware"])

    def test_unknown_command_prints_usage_and_exits_2(self):
        result = subprocess.run([HELPER, "frobnicate"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)


@unittest.skipUnless(shutil.which("gcc") and shutil.which("nm") and shutil.which("ld"),
                     "needs gcc, ld and nm")
class BlobSymbolTests(unittest.TestCase):
    """gen-syms-h.sh aliases resolve to the blob's local functions."""

    def test_aliases_land_on_the_local_functions(self):
        with tempfile.TemporaryDirectory() as work:
            w = Path(work)
            # A stand-in blob: one global anchor and two local functions.
            (w / "blob.c").write_text(
                "int wlc_attach(void) { return 0; }\n"
                "static int __attribute__((used,noinline)) wlc_one(void) { return 1; }\n"
                "static int __attribute__((used,noinline)) wlc_two(void) { return 2; }\n"
                "int keep(void) { return wlc_one() + wlc_two(); }\n")
            subprocess.run(["gcc", "-O1", "-fno-pic", "-c", "blob.c", "-o", "blob.o"], cwd=w, check=True)
            (w / "syms.txt").write_text("wlc_one\nwlc_two\n")
            header = subprocess.run([ROOT / "wl" / "gen-syms-h.sh", w / "blob.o", w / "syms.txt"],
                                    capture_output=True, text=True, check=True).stdout
            (w / "awdl_blob_syms.h").write_text(header)
            (w / "shim.c").write_text(
                '#include "awdl_blob_syms.h"\n'
                "extern int wlc_one(void); extern int wlc_two(void);\n"
                "int call_one(void) { return wlc_one(); }\n"
                "int call_two(void) { return wlc_two(); }\n")
            subprocess.run(["gcc", "-O1", "-fno-pic", "-c", "shim.c", "-o", "shim.o"], cwd=w, check=True)
            # Link as the kernel build does for a module, then let ld place it.
            subprocess.run(["ld", "-r", "shim.o", "blob.o", "-o", "mod.o"], cwd=w, check=True)
            subprocess.run(["ld", "-e", "call_one", "-Ttext=0x400000", "mod.o", "-o", "mod"],
                           cwd=w, check=True)
            syms = {}
            for line in subprocess.run(["nm", w / "mod"], capture_output=True, text=True).stdout.splitlines():
                addr, _, name = line.split()
                syms[name] = int(addr, 16)
            disasm = subprocess.run(["objdump", "-d", "--no-show-raw-insn", w / "mod"],
                                    capture_output=True, text=True).stdout
            for caller, target in (("call_one", "wlc_one"), ("call_two", "wlc_two")):
                body = disasm.split(f"<{caller}>:")[1].split("\n\n")[0]
                self.assertIn(f"{syms[target]:x} <{target}>", body)


class SupervisorLifecycleTests(unittest.TestCase):
    """From omdrop-awdl's tests, plus the stop/start race."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.helper = self.root / "omdrop-discoverable"
        self.helper.write_text("#!/usr/bin/env bash\nsleep 30\n")
        self.helper.chmod(0o755)
        self.processes = []

    def tearDown(self):
        for process in self.processes:
            process.terminate()
        for process in self.processes:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def spawn(self, *args):
        process = subprocess.Popen([self.helper, *args])
        self.processes.append(process)
        time.sleep(0.05)
        return process

    def run_fragment(self, body, supervisor_uid=os.getuid()):
        source = HELPER.read_text()
        start = source.index("supervisor_pid(){")
        fragment = source[start:source.index("cmd_start(){", start)]
        uid_line = "" if supervisor_uid is None else f"SUPERVISOR_UID={supervisor_uid}\n"
        # A live omdrop-core window on the test machine must not count.
        harness = (f"set -uo pipefail\nRUN={self.run_dir}\nSELF={self.helper}\n{uid_line}{fragment}\n"
                   f"CORE_RADIO={self.root}/no-omdrop-core\n{body}\n")
        return subprocess.run(["bash", "-c", harness], capture_output=True, text=True)

    def test_recorded_supervisor_is_recognized(self):
        supervisor = self.spawn("__supervise", "0", "0")
        (self.run_dir / "supervisor").write_text(str(supervisor.pid))
        self.assertEqual(self.run_fragment("supervisor_alive").returncode, 0)

    def test_all_owned_supervisors_are_enumerated(self):
        first = self.spawn("__supervise", "0", "0")
        second = self.spawn("__supervise", "0", "0")
        unrelated = subprocess.Popen([self.helper, "start", "0"])
        self.processes.append(unrelated)
        time.sleep(0.05)
        result = self.run_fragment("supervisor_pids")
        self.assertEqual(set(result.stdout.split()), {str(first.pid), str(second.pid)})

    def test_stop_waits_for_a_supervisor_still_tearing_down(self):
        self.helper.write_text("#!/usr/bin/env bash\ntrap 'sleep 2; exit 0' TERM\n"
                               "while :; do sleep 0.1 & wait $!; done\n")
        supervisor = self.spawn("__supervise", "0", "0")
        started = time.monotonic()
        result = self.run_fragment(f"kill -TERM {supervisor.pid}; wait_supervisors_gone")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(time.monotonic() - started, 1.5)
        self.assertIsNotNone(supervisor.poll())

    def test_the_supervisor_acts_on_term_during_its_interval_sleep(self):
        source = HELPER.read_text()
        start = source.index("supervise(){")
        supervise = source[start:source.index("\n}\n", start) + 3]
        start = source.index("teardown(){")
        teardown = source[start:source.index("\n}\n", start) + 3]
        (self.run_dir / "until").write_text("0")
        harness = f"""
set -uo pipefail
RUN={self.run_dir} IF=awdl0 LIB=/nonexistent ADV_FLAGS=0 ADV_COUNT=1 ADV_INTERVAL=30
SPAWNED=()
log(){{ :; }}; spawn(){{ :; }}; python3(){{ :; }}; ip(){{ :; }}; rx_watch(){{ :; }}; cap_log(){{ :; }}
nudge_peers(){{ :; }}; mdns_reclaim(){{ :; }}; kill_children(){{ :; }}; session_release(){{ :; }}
wifi_pin(){{ :; }}; powersave_hold(){{ :; }}; ble_up(){{ :; }}; awdl0_ready(){{ :; }}
is_duration(){{ :; }}; is_uint(){{ [[ $1 =~ ^[0-9]+$ ]]; }}; now(){{ date +%s; }}
supervisor_pid(){{ cat "$RUN/supervisor"; }}
{teardown}
{supervise}
supervise 0 0
"""
        process = subprocess.Popen(["bash", "-c", harness])
        self.processes.append(process)
        time.sleep(1)
        process.terminate()
        self.assertEqual(process.wait(timeout=5), 0)
        self.assertEqual((self.run_dir / "reason").read_text(), "stopped")

    def test_a_lookalike_process_from_another_uid_is_ignored(self):
        self.helper.write_text("#!/usr/bin/env bash\ntrap '' TERM\nsleep 30\n")
        lookalike = self.spawn("__supervise", "0", "0")
        supervisor_uid = None if os.getuid() != 0 else 65534
        started = time.monotonic()
        result = self.run_fragment(
            f"supervisor_pids; kill -TERM {lookalike.pid}; wait_supervisors_gone",
            supervisor_uid=supervisor_uid,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "")
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIsNone(lookalike.poll())


if __name__ == "__main__":
    unittest.main()
