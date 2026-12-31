import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.support import POSIX, REPO

SHELL = sorted((REPO / "godot/scripts").glob("*.sh"))
PYTHON = sorted(p for d in ("analysis", "tools", "godot/scripts", "tests") for p in (REPO / d).glob("*.py"))
RESULTS = REPO / "godot/results/Linux-aarch64"


class Syntax(unittest.TestCase):
    def test_scripts_have_unix_line_endings(self):
        for path in SHELL + PYTHON:
            with self.subTest(path.name):
                self.assertNotIn(b"\r", path.read_bytes())

    def test_python_compiles(self):
        for path in PYTHON:
            with self.subTest(path.name):
                compile(path.read_text(encoding="utf-8"), str(path), "exec")

    @unittest.skipUnless(POSIX, "needs a POSIX shell")
    def test_shell_parses(self):
        for shell in filter(shutil.which, ("sh", "bash", "dash")):
            for path in SHELL:
                with self.subTest(f"{shell} {path.name}"):
                    subprocess.run([shell, "-n", str(path)], check=True)


class Docs(unittest.TestCase):
    def test_relative_links_exist(self):
        for doc in REPO.glob("**/*.md"):
            for target in re.findall(r"\]\(([^)#\s]+)", doc.read_text(encoding="utf-8")):
                if "://" not in target:
                    with self.subTest(f"{doc.relative_to(REPO)} -> {target}"):
                        self.assertTrue((doc.parent / target).exists())

    def test_pins_match_the_scripts(self):
        pinned = (REPO / "godot/PINNED.md").read_text(encoding="utf-8")
        for name in ("fetch.sh", "prepare-demo.sh"):
            text = (REPO / "godot/scripts" / name).read_text(encoding="utf-8")
            pins = re.findall(r'"([0-9a-f]{40,64})"', text)
            self.assertTrue(pins)
            for pin in pins:
                with self.subTest(f"{name} {pin[:12]}"):
                    self.assertIn(pin, pinned)

    def test_baseline_rows_match_the_committed_json(self):
        measured = {}
        for path in RESULTS.glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            summary = data["summary"]
            measured.setdefault(summary["frames"], []).append((summary["p50_ms"], data["gpu_busy"]))
        doc = (REPO / "docs/godot-arm64-baseline.md").read_text(encoding="utf-8")
        # Frames | p50 | [p95 |] GPU busy
        rows = re.findall(
            r"^\| [^|]+ \| (\d+) \| ([\d.]+) ms \|(?: [\d.]+ ms \|)? (0\.\d{3}) \|", doc, re.M)
        self.assertGreaterEqual(len(rows), 6)
        for frames, p50, busy in rows:
            with self.subTest(frames=frames):
                decimals = len(p50.partition(".")[2])
                runs = [(f"{a:.{decimals}f}", f"{b:.3f}") for a, b in measured.get(int(frames), [])]
                self.assertIn((p50, busy), runs)


@unittest.skipUnless(POSIX, "needs a POSIX shell")
class ShellScripts(unittest.TestCase):
    """Run the real scripts in a scratch copy with stub commands on PATH."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        # A space in the path catches missing quotes.
        self.repo = self.home / "my lab"
        self.scripts = self.repo / "godot/scripts"
        self.scripts.mkdir(parents=True)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        for path in SHELL:
            shutil.copy(path, self.scripts)

    def stub(self, path, body):
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    def run_script(self, name):
        env = {**os.environ, "HOME": str(self.home), "PATH": f"{self.bin}:{os.environ['PATH']}"}
        return subprocess.run(["sh", str(self.scripts / name)], env=env,
                              capture_output=True, text=True, timeout=30)

    def prepare_benchmark(self, godot_exit=0):
        godot = self.home / "fake godot"
        self.stub(godot, f"echo importing\nexit {godot_exit}\n")
        self.stub(self.scripts / "prepare-demo.sh", f"echo '{self.home}'\n")
        self.stub(self.scripts / "install-user.sh", f"echo '{godot}'\n")
        self.stub(self.bin / "uname", '[ "$1" = -s ] && echo Linux || echo aarch64\n')
        (self.scripts / "sample_host.py").write_text("raise SystemExit(0)\n")
        tools = self.repo / "tools"
        tools.mkdir()
        (tools / "msm_perfcntr_sample.py").write_text("")
        return self.repo / "godot/results/Linux-aarch64"

    def test_printed_counter_command_works_from_the_repo(self):
        results = self.prepare_benchmark()
        proc = self.run_script("run-benchmark.sh")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        text = (results / "counters-optional.txt").read_text()
        # Results get committed, so the file must not name the home directory.
        self.assertNotIn(str(self.home), text)
        command = text[text.index("sudo python3"):text.index("\n\nUse --focus-app")]
        probe = "sudo() { shift; printf '%s\\n' \"$@\"; }\n" + command
        words = subprocess.run(["sh", "-c", probe], env={**os.environ, "HOME": str(self.home)},
                               capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertTrue(Path(words[0]).is_file(), words[0])
        self.assertEqual(Path(words[words.index("--out") + 1]).parent.resolve(), results.resolve())

    def test_failed_import_names_its_log(self):
        self.prepare_benchmark(godot_exit=1)
        proc = self.run_script("run-benchmark.sh")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("import.log", proc.stderr)

    def test_interrupted_download_is_not_kept(self):
        self.stub(self.bin / "curl", DROPPED_CURL)
        self.assertNotEqual(self.run_script("fetch.sh").returncode, 0)
        self.assertFalse((self.repo / "godot/cache/SHA512-SUMS.txt").exists())


# Writes half a file to the -o argument, then fails like a dropped connection.
DROPPED_CURL = """
while [ $# -gt 0 ]; do
    if [ "$1" = -o ]; then echo partial > "$2"; fi
    shift
done
exit 18
"""


if __name__ == "__main__":
    unittest.main()
