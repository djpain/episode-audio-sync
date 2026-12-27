#!/usr/bin/env python3
"""Tests for the uv-based project environment and wrappers.

Run with the project Python:
  uv run python -m unittest tests.test_env -v

The tests use temp copies and stub executables. They do not need the
project `.venv`, the AutoSync submodule, a GPU or episode media.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestProjectEnvironment(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="envtest-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("AUTOSYNC_PY", "AUTOSYNC_BIN", "AUTOSYNC_DIR", "WORK")}
        self.env["HOME"] = str(self.home)

    def stub_python(self, path):
        path.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n')
        path.chmod(0o755)

    def test_sync_episodes_uses_project_paths(self):
        """sync-episodes.sh must find python and autosync inside the repo."""
        proj = self.tmp / "project"
        (proj / "bin").mkdir(parents=True)
        (proj / ".venv" / "bin").mkdir(parents=True)
        shutil.copy2(ROOT / "sync-episodes.sh", proj / "sync-episodes.sh")
        wrapper = proj / "bin" / "autosync"
        wrapper.write_text("#!/usr/bin/env bash\nexit 0\n")
        wrapper.chmod(0o755)
        self.stub_python(proj / ".venv" / "bin" / "python")
        manifest = proj / "m.tsv"
        manifest.write_text("ep\ttarget\tsrc1\tsrc2\n")
        r = subprocess.run(
            ["bash", str(proj / "sync-episodes.sh"),
             "--manifest", str(manifest), "--work", str(proj / "work")],
            env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("missing autosync wrapper", r.stderr)
        self.assertNotIn("missing AutoSync python", r.stderr)
        self.assertIn("episodes=0", r.stdout)

    def test_sync_episodes_env_overrides_still_work(self):
        """AUTOSYNC_PY and AUTOSYNC_BIN still override the project paths."""
        proj = self.tmp / "project2"
        (proj / "bin").mkdir(parents=True)
        shutil.copy2(ROOT / "sync-episodes.sh", proj / "sync-episodes.sh")
        wrapper = proj / "bin" / "fake-autosync"
        wrapper.write_text("#!/usr/bin/env bash\nexit 0\n")
        wrapper.chmod(0o755)
        manifest = proj / "m.tsv"
        manifest.write_text("ep\ttarget\tsrc1\tsrc2\n")
        env = dict(self.env)
        env["AUTOSYNC_PY"] = sys.executable
        env["AUTOSYNC_BIN"] = str(wrapper)
        r = subprocess.run(
            ["bash", str(proj / "sync-episodes.sh"),
             "--manifest", str(manifest), "--work", str(proj / "work")],
            env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("episodes=0", r.stdout)

    def test_autosync_wrapper_uses_project_python(self):
        """bin/autosync runs autosync.py with $ROOT/.venv/bin/python."""
        src = ROOT / "bin" / "autosync"
        self.assertTrue(src.is_file(), "bin/autosync is missing")
        proj = self.tmp / "wrap"
        (proj / "bin").mkdir(parents=True)
        (proj / ".venv" / "bin").mkdir(parents=True)
        shutil.copy2(src, proj / "bin" / "autosync")
        py = proj / ".venv" / "bin" / "python"
        os.symlink(sys.executable, py)
        fake = self.tmp / "fake_autosync"
        (fake / "AutoSync").mkdir(parents=True)
        (fake / "AutoSync" / "autosync.py").write_text(
            "import json, sys\n"
            "print(json.dumps([sys.executable, sys.argv[1:]]))\n")
        env = dict(self.env)
        env["AUTOSYNC_DIR"] = str(fake)
        r = subprocess.run([str(proj / "bin" / "autosync"), "a", "b"],
                           env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        exe, args = json.loads(r.stdout)
        self.assertEqual(args, ["a", "b"])
        self.assertEqual(Path(exe).resolve(), py.resolve())

    def test_autosync_wrapper_reports_missing_checkout(self):
        """bin/autosync stops with a submodule instruction if the checkout is empty."""
        src = ROOT / "bin" / "autosync"
        self.assertTrue(src.is_file(), "bin/autosync is missing")
        empty = self.tmp / "empty"
        empty.mkdir()
        env = dict(self.env)
        env["AUTOSYNC_DIR"] = str(empty)
        env["AUTOSYNC_PY"] = sys.executable
        r = subprocess.run([str(src)], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("git submodule update --init", r.stderr)

    def test_python_whisper_sets_cuda_library_path(self):
        """bin/python-whisper adds the CUDA libs without empty path entries."""
        src = ROOT / "bin" / "python-whisper"
        self.assertTrue(src.is_file(), "bin/python-whisper is missing")
        proj = self.tmp / "whisper"
        (proj / "bin").mkdir(parents=True)
        (proj / ".venv" / "bin").mkdir(parents=True)
        shutil.copy2(src, proj / "bin" / "python-whisper")
        site = proj / ".venv" / "lib" / "python3.12" / "site-packages"
        cublas = site / "nvidia" / "cublas" / "lib"
        cudnn = site / "nvidia" / "cudnn" / "lib"
        cublas.mkdir(parents=True)
        cudnn.mkdir(parents=True)
        py = proj / ".venv" / "bin" / "python"
        py.write_text(
            "#!/usr/bin/env bash\n"
            'if [[ ${1:-} == -c ]]; then\n'
            '  case "${2:-}" in\n'
            "    *faster_whisper*) exit 0 ;;\n"
            "    *sysconfig*) printf '%s\\n' \"$STUB_SITE\"; exit 0 ;;\n"
            "  esac\n"
            "fi\n"
            "printf '%s' \"${LD_LIBRARY_PATH:-}\"\n")
        py.chmod(0o755)
        env = dict(self.env)
        env["STUB_SITE"] = str(site)
        env.pop("LD_LIBRARY_PATH", None)
        r = subprocess.run([str(proj / "bin" / "python-whisper"), "script.py"],
                           env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        entries = r.stdout.split(":")
        self.assertEqual(len(entries), 2, r.stdout)
        self.assertTrue(all(entries), f"empty entry in {r.stdout!r}")
        self.assertIn(str(cublas), entries)
        self.assertIn(str(cudnn), entries)
        env["LD_LIBRARY_PATH"] = "/opt/keep"
        r = subprocess.run([str(proj / "bin" / "python-whisper"), "script.py"],
                           env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        entries = r.stdout.split(":")
        self.assertEqual(len(entries), 3, r.stdout)
        self.assertTrue(all(entries), f"empty entry in {r.stdout!r}")
        self.assertEqual(entries[-1], "/opt/keep")

    def test_pyproject_declares_environment(self):
        """pyproject.toml lists the base packages and the whisper extra."""
        data = tomllib.loads((ROOT / "pyproject.toml").read_text())
        deps = data["project"]["dependencies"]
        for name in ("numpy", "scipy", "pillow"):
            self.assertTrue(any(re.match(rf"^{name}\b", d) for d in deps),
                            f"missing {name} in dependencies")
        whisper = data["project"]["optional-dependencies"]["whisper"]
        self.assertTrue(any(re.match(r"^faster-whisper\b", d) for d in whisper),
                        "missing faster-whisper in the whisper extra")


if __name__ == "__main__":
    unittest.main()
