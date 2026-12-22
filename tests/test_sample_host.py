import contextlib
import io
import json
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.support import POSIX, load

host = load("godot/scripts/sample_host.py")

GOOD = {"frames": 100, "width": 1280, "height": 720}


class ProcParsers(unittest.TestCase):
    def with_text(self, text):
        return mock.patch.object(host, "read_text", return_value=text)

    def test_cpu_time_with_a_hostile_process_name(self):
        fields = ["S"] + ["0"] * 10 + ["120", "30"] + ["0"] * 10
        with self.with_text("12 (a) b (c) " + " ".join(fields)):
            self.assertEqual(host.proc_cpu_jiffies(12), 150)

    def test_cpu_time_of_a_missing_or_short_stat(self):
        for text in ("", "12 no parens", "12 (x) S 0 0"):
            with self.subTest(text=text), self.with_text(text):
                self.assertIsNone(host.proc_cpu_jiffies(12))

    def test_rss(self):
        with self.with_text("Name:\tx\nVmRSS:\t  2048 kB\n"):
            self.assertEqual(host.proc_rss_kb(1), 2048)
        with self.with_text("Name:\tzombie\n"):
            self.assertIsNone(host.proc_rss_kb(1))

    def test_zram_ignores_other_swap(self):
        with self.with_text(
            "Filename Type Size Used Priority\n"
            "/dev/zram0 partition 100 40 100\n/swapfile file 100 7 1\n/dev/zram1 partition 9 2 1\n"
        ):
            self.assertEqual(host.zram_used_kb(), 42)

    def test_meminfo_skips_malformed_lines(self):
        with self.with_text("MemAvailable:  123 kB\nbroken\nX: y\n"):
            self.assertEqual(host.meminfo(), {"MemAvailable": 123})

    def test_focus(self):
        for text, want in (("GAMESCOPE_FOCUSED_APP(CARDINAL) = 769", 769),
                           ("GAMESCOPE_FOCUSED_APP:  not found.", None), (None, None)):
            with self.subTest(text=text), mock.patch.object(host, "xprop", return_value=text):
                self.assertEqual(host.focus_id(":0"), want)


class Fdinfo(unittest.TestCase):
    def test_directory_that_cannot_be_listed(self):
        # Another user's process, or one that exits between the two calls.
        with mock.patch.object(Path, "is_dir", return_value=True), \
                mock.patch.object(Path, "iterdir", side_effect=PermissionError):
            self.assertIsNone(host.fdinfo_gpu(1))
            self.assertIsNone(load("tools/msm_perfcntr_sample.py").fdinfo_gpu(1))


@unittest.skipUnless(POSIX, "needs a pty")
class FakeGodot(unittest.TestCase):
    """Run main() against a small script that stands in for the editor."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.out = self.tmp / "results" / "mobile.json"

    def run_main(self, body, engine=lambda _pid: None):
        godot = self.tmp / "godot"
        godot.write_text(
            f"#!{sys.executable}\nimport json, sys, time\n"
            "def say(text):\n    print(text, flush=True)\n"
            "say('BENCHMARK_READY')\nsay('BENCHMARK_MEASURE_START')\n"
            + textwrap.dedent(body)
        )
        godot.chmod(0o755)
        argv = ["sample_host", "--godot", str(godot), "--project", str(self.tmp),
                "--renderer", "mobile", "--driver", "vulkan", "--out", str(self.out)]
        with mock.patch("sys.argv", argv), \
                mock.patch.object(host, "fdinfo_gpu", side_effect=engine), \
                mock.patch.object(host, "xprop", return_value=None), \
                mock.patch.object(host, "memory_stop", return_value=None), \
                contextlib.redirect_stdout(io.StringIO()):
            code = host.main()
        return code, json.loads(self.out.read_text())

    def done(self, summary=GOOD):
        return f"say('BENCHMARK_DONE ' + {json.dumps(summary)!r})\n"

    def test_success(self):
        code, report = self.run_main(self.done())
        self.assertEqual(code, 0)
        self.assertEqual(report["summary"], GOOD)
        self.assertEqual(report["exit_code"], 0)

    def test_gpu_busy_excludes_shutdown_time(self):
        start = time.monotonic()
        code, report = self.run_main(
            "time.sleep(1)\n" + self.done() + "time.sleep(1)\n",
            engine=lambda _pid: int((time.monotonic() - start) * 0.9e9),
        )
        self.assertEqual(code, 0)
        self.assertAlmostEqual(report["gpu_busy"], 0.9, delta=0.02)
        self.assertGreater(report["wall_s"], 1.9)

    def test_gpu_busy_survives_an_unreadable_last_sample(self):
        start = time.monotonic()

        def engine(_pid):
            elapsed = time.monotonic() - start
            return int(elapsed * 0.9e9) if elapsed < 1.0 else None

        _, report = self.run_main("time.sleep(1.5)\n" + self.done(), engine=engine)
        self.assertAlmostEqual(report["gpu_busy"], 0.9, delta=0.02)

    def test_sample_spacing(self):
        _, report = self.run_main("time.sleep(1.6)\n" + self.done())
        times = [row["t"] for row in report["samples"]]
        # The last sample is taken at BENCHMARK_DONE, whatever the spacing.
        for before, after in zip(times[:-2], times[1:-1]):
            self.assertGreaterEqual(after - before, 0.49)
        self.assertGreaterEqual(times[-1], 1.5)

    def test_large_shutdown_output_does_not_block_the_child(self):
        # More than a pty buffers. If nobody reads it the child never exits.
        code, report = self.run_main(
            self.done() + "for i in range(4000):\n    print('leaked object', i)\nsay('last line')\n")
        self.assertEqual((code, report["exit_code"]), (0, 0))
        self.assertIn("last line", self.out.with_suffix(".log").read_text())

    def test_report_does_not_contain_the_local_path(self):
        _, report = self.run_main(self.done())
        self.assertEqual(report["log"], "mobile.log")
        self.assertNotIn(str(self.tmp), self.out.read_text())

    def test_failures(self):
        cases = {
            "fail without a reason": "say('BENCHMARK_FAIL ')\n",
            "fail with a reason": "say('BENCHMARK_FAIL no level')\n",
            "non-zero exit": self.done() + "sys.exit(3)\n",
            "too few frames": self.done({**GOOD, "frames": 29}),
            "null frames": self.done({**GOOD, "frames": None}),
            "wrong size": self.done({**GOOD, "width": 1920}),
            "summary is not an object": "say('BENCHMARK_DONE 5')\n",
            "truncated summary": "say('BENCHMARK_DONE {\"frames\": 10')\n",
            "no summary": "",
        }
        for name, body in cases.items():
            with self.subTest(name):
                code, _ = self.run_main(body)
                self.assertEqual(code, 1)

    def test_text_split_across_reads(self):
        _, _ = self.run_main(
            "sys.stdout.buffer.write(b'caf\\xc3'); sys.stdout.flush(); time.sleep(0.3)\n"
            "sys.stdout.buffer.write(b'\\xa9\\n'); sys.stdout.flush()\n" + self.done())
        self.assertIn("caf\u00e9", self.out.with_suffix(".log").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
