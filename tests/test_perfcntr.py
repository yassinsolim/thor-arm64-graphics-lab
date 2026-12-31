import contextlib
import io
import json
import os
import struct
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from tests.support import POSIX, load

perf = load("tools/msm_perfcntr_sample.py")

NAMES = ["a", "b"]
PERIOD = 16 + 8 * len(NAMES)


def record(timestamp, seqno, *values):
    return struct.pack("<QII", timestamp, seqno, 0) + struct.pack(f"<{len(values)}Q", *values)


def row(timestamp, seqno, **values):
    return {"timestamp": timestamp, "seqno": seqno, "values": values}


class Uapi(unittest.TestCase):
    """Layouts from include/uapi/drm/msm_drm.h at v7.2."""

    def test_ioctl_number(self):
        self.assertEqual(perf.IOC_PERFCNTR, 0x4020644E)

    def test_group_blob(self):
        blobs, holds = perf.build_group_blobs([("SP", [(7, "x"), (9, "y")])])
        self.assertEqual(len(blobs[0]), perf.GROUP_SIZE)
        name, count, pad, address = struct.unpack("<16sIIQ", blobs[0])
        self.assertEqual((name.rstrip(b"\0"), count, pad), (b"SP", 2, 0))
        self.assertNotEqual(address, 0)
        self.assertEqual(holds[0].raw[:8], struct.pack("<II", 7, 9))

    def test_counters_fit_the_hardware_slots(self):
        # One counter too many makes the kernel refuse the whole stream.
        slots = {"SP": 24, "TP": 12, "UCHE": 12, "CCU": 5, "CP": 13}
        for group, used in Counter(g for g, _, _ in perf.COUNTERS).items():
            self.assertLessEqual(used, slots[group], group)

    def test_counter_names_are_unique(self):
        # Samples are keyed by name, so a duplicate would drop a counter.
        names = [name for _, _, name in perf.COUNTERS]
        self.assertEqual(len(names), len(set(names)))

    def test_names_follow_the_kernel_order(self):
        # The kernel writes values group by group, in request order.
        grouped = perf.groups_from_counters([("SP", 1, "a"), ("TP", 2, "b"), ("SP", 3, "c")])
        self.assertEqual(grouped, [("SP", [(1, "a"), (3, "c")]), ("TP", [(2, "b")])])


class Deltas(unittest.TestCase):
    def test_contiguous_is_last_minus_first(self):
        rows = [row(10, 0, a=100), row(20, 1, a=130), row(30, 2, a=170)]
        self.assertEqual(perf.deltas(rows), {"a": 70, "always_on_ticks": 20})

    def test_counter_reset_in_a_gap_is_skipped(self):
        # A GPU suspend restarts seqno and the counters. Last minus first
        # would be 60 - 1000.
        rows = [row(10, 7, a=1000), row(20, 8, a=1050), row(90, 0, a=5), row(100, 1, a=60)]
        self.assertEqual(perf.deltas(rows), {"a": 105, "always_on_ticks": 20})

    def test_seqno_wrap_is_not_a_gap(self):
        rows = [row(10, 0xFFFFFFFF, a=1), row(20, 0, a=4)]
        self.assertEqual(perf.deltas(rows), {"a": 3, "always_on_ticks": 10})

    def test_too_few_rows(self):
        self.assertEqual(perf.deltas([]), {})
        self.assertEqual(perf.deltas([row(1, 0, a=1)]), {})


class Summary(unittest.TestCase):
    def test_no_data_has_no_ratios(self):
        summary = perf.summarize({})
        self.assertIsNone(summary["sp_alu_per_busy"])
        self.assertEqual(summary["uche_vbif_read_beats"], 0)

    def test_ratios(self):
        summary = perf.summarize({
            "sp_busy_cycles": 200, "sp_alu_working_cycles": 50,
            "tp_l1_requests": 10, "tp_l1_misses": 6,
            "uche_vbif_read_beats_ch0": 3, "uche_vbif_read_beats_ch1": 4,
        })
        self.assertEqual(summary["sp_alu_per_busy"], 0.25)
        self.assertEqual(summary["tp_l1_miss_rate"], 0.6)
        self.assertEqual(summary["uche_vbif_read_beats"], 7)


class IniFlags(unittest.TestCase):
    def test_reads_only_the_known_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            ini = Path(tmp) / "GameUserSettings.ini"
            ini.write_text("[x]\nFSR_FG=False\r\nFSR=3\nPlayerName=secret\nResolutionSizeX = 1280\n")
            flags = perf.ini_flags(ini)
        self.assertEqual(flags["FSR_FG"], "False")
        self.assertNotIn("PlayerName", flags)

    def test_missing_file(self):
        self.assertEqual(perf.ini_flags(Path("/nonexistent/x.ini")), {})


@unittest.skipUnless(POSIX, "needs non-blocking pipes")
class Stream(unittest.TestCase):
    def run_sample(self, data, focus, keep_open=True, check_focus=True):
        reader, writer = os.pipe()
        os.set_blocking(reader, False)
        os.write(writer, data)
        if not keep_open:
            os.close(writer)
        try:
            with mock.patch.object(perf, "focus_app", return_value=focus):
                return perf.sample(reader, 0.05, NAMES, PERIOD, 42, check_focus)
        finally:
            os.close(reader)
            if keep_open:
                os.close(writer)

    def test_good_capture(self):
        data = record(1, 0, 10, 20) + record(2, 1, 11, 22) + record(3, 5, 12, 24)
        rows, gaps, focus_log, invalid = self.run_sample(data, focus=42)
        self.assertEqual([r["values"] for r in rows],
                         [{"a": 10, "b": 20}, {"a": 11, "b": 22}, {"a": 12, "b": 24}])
        self.assertEqual(gaps, 1)
        self.assertEqual(focus_log[0]["focus"], 42)
        self.assertIsNone(invalid)

    def test_partial_record_is_not_parsed(self):
        rows, *_ = self.run_sample(record(1, 0, 10, 20) + b"\1" * (PERIOD - 1), focus=42)
        self.assertEqual(len(rows), 1)

    def test_unreadable_focus_is_invalid(self):
        *_, invalid = self.run_sample(record(1, 0, 1, 1), focus=None)
        self.assertTrue(invalid)

    def test_other_focus_is_invalid(self):
        *_, invalid = self.run_sample(record(1, 0, 1, 1), focus=7)
        self.assertTrue(invalid)

    def test_early_end_of_stream_is_invalid(self):
        data = record(1, 0, 1, 1) + record(2, 1, 1, 1)
        *_, invalid = self.run_sample(data, focus=42, keep_open=False)
        self.assertTrue(invalid)


@unittest.skipUnless(POSIX, "needs non-blocking pipes")
class CommandLine(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.out = self.tmp / "out.json"

    def run_main(self, *argv, focus=7, samples=3):
        opened = []

        def open_stream(_grouped):
            opened.append(True)
            reader, writer = os.pipe()
            os.set_blocking(reader, False)
            values = [0] * len(perf.COUNTERS)
            os.write(writer, b"".join(record(i, i, *values) for i in range(samples)))
            return writer, reader, []

        env = {k: v for k, v in os.environ.items() if not k.startswith("SUDO_")}
        env["HOME"] = str(self.tmp)
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(perf, "open_stream", open_stream), \
                mock.patch.object(perf, "focus_app", return_value=focus), \
                mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("sys.argv", ["sampler", "--seconds", "0.05", *argv]), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                code = perf.main()
            except SystemExit as exc:
                code = exc.code
        return code, bool(opened), stdout.getvalue() + stderr.getvalue()

    def test_allow_current_samples_with_another_focus(self):
        code, _, _ = self.run_main("--allow-current", "--out", str(self.out))
        report = json.loads(self.out.read_text())
        self.assertEqual((code, report["valid"], report["samples"]), (0, True, 3))

    def test_allow_current_precheck_passes(self):
        code, opened, _ = self.run_main("--allow-current", "--precheck")
        self.assertEqual((code, opened), (0, False))

    def test_default_refuses_before_opening_the_stream(self):
        code, opened, _ = self.run_main("--out", str(self.out))
        self.assertEqual((code, opened), (2, False))

    def test_wrong_focus_app_refuses(self):
        code, opened, _ = self.run_main(
            "--focus-app", "42", "--focus-wait", "0", "--out", str(self.out))
        self.assertEqual((code, opened), (2, False))

    def test_empty_capture_is_invalid(self):
        code, _, _ = self.run_main("--no-focus-check", "--out", str(self.out), samples=0)
        self.assertEqual(code, 3)
        self.assertFalse(json.loads(self.out.read_text())["valid"])

    def test_missing_out_directory_fails_before_the_capture(self):
        code, opened, text = self.run_main(
            "--no-focus-check", "--out", str(self.tmp / "missing" / "out.json"))
        self.assertEqual((code, opened), (2, False))
        self.assertIn("missing", text)

    def test_settings_file_is_only_read_for_the_first_descendant_capture(self):
        ini = self.tmp / perf.TFD_INI
        ini.parent.mkdir(parents=True)
        ini.write_text("FSR_FG=True\n")
        for argv, want in ((["--no-focus-check"], {}), (["--focus-app", "7"], {}),
                           (["--allow-current"], {"FSR_FG": "True"})):
            with self.subTest(argv):
                code, _, _ = self.run_main(*argv, "--out", str(self.out))
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(self.out.read_text())["settings"], want)

    def test_without_pid_no_process_is_guessed(self):
        self.run_main("--no-focus-check", "--out", str(self.out))
        self.assertIsNone(json.loads(self.out.read_text())["pid"])


if __name__ == "__main__":
    unittest.main()
