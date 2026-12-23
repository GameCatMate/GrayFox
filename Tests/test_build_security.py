import hashlib
import io
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ("GrayFox" if (ROOT / "GrayFox/build.py").is_file() else "Firefox")))
import build


class BuildSecurity(unittest.TestCase):
    def test_image_budget_and_atomic_publish(self):
        for body, length in [(b"abcd", "4"), (b"abcde", None), (b"abc", "8"),
                             (b"ab", None), (b"xyz", "3"), (b"abc", "3")]:
            with self.subTest(body=body, length=length), tempfile.TemporaryDirectory() as temp:
                cache = Path(temp)
                source = io.BytesIO(body)
                source.headers = {} if length is None else {"Content-Length": length}
                source.read1 = source.read
                with patch.object(build, "CACHE", cache), patch.dict(build.LOCK, size=3, sha256=hashlib.sha256(b"abc").hexdigest()), \
                     patch.object(build.urllib.request, "urlopen", return_value=source), \
                     patch.object(build.subprocess, "run", side_effect=[RuntimeError("verified"), None]):
                    if body == b"abc" and length == "3":
                        with self.assertRaisesRegex(RuntimeError, "verified"):
                            build.prepare_upstream("https://example.invalid/image")
                        self.assertEqual(next((cache / "upstream").glob("*.dmg")).read_bytes(), body)
                    else:
                        with self.assertRaises(ValueError):
                            build.prepare_upstream("https://example.invalid/image")
                        self.assertEqual(list((cache / "upstream").iterdir()), [])

    def test_transfer_deadline(self):
        with patch.object(build.time, "monotonic", side_effect=[0, 601]):
            with self.assertRaises(TimeoutError):
                build.verify_image(io.BytesIO(b"data"))

    def test_chromium_checkout_identity_and_repeat_build(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            scripts = root / "Chromium"
            scripts.mkdir()
            for item in (ROOT / "Chromium").glob("*"):
                if item.is_file():
                    (scripts / item.name).write_bytes(item.read_bytes())
            version = "157.0.8103.78-1.1"
            checkout = root / ".build" / ("ungoogled-chromium-macos-" + version)
            checkout.mkdir(parents=True)
            def git(*args):
                return subprocess.check_output(["git", "-C", str(checkout), *args], stderr=subprocess.PIPE, text=True).strip()
            git("init")
            git("remote", "add", "origin", "https://github.com/ungoogled-software/ungoogled-chromium-macos.git")
            (checkout / "patches/ungoogled-chromium/macos").mkdir(parents=True)
            series = checkout / "patches/series"
            series.write_text("original\n")
            script = checkout / "build.sh"
            script.write_text("/opt/homebrew/bin/esbuild --version\n")
            git("add", "patches", "build.sh")
            git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
                "commit", "-m", "fixture")
            git("tag", version)
            prepare = scripts / "prepare.sh"
            def run():
                return subprocess.run(["sh", str(prepare)], capture_output=True, text=True)
            self.assertNotEqual(run().returncode, 0)
            self.assertEqual(series.read_text(), "original\n")
            prepare.write_text(re.sub(r"(?m)^commit=[a-f0-9]{40}$", "commit=" + git("rev-parse", "HEAD"), prepare.read_text()))
            for _ in range(2):
                result = run()
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(series.read_text().count("mybro-group-picker.patch"), 1)
            self.assertEqual(script.read_text(), "esbuild --version\n")
            script.write_text("unexpected\n")
            self.assertNotEqual(run().returncode, 0)
            self.assertEqual(script.read_text(), "unexpected\n")
            script.write_text("esbuild --version\n")
            git("remote", "set-url", "origin", "https://example.invalid/another")
            self.assertNotEqual(run().returncode, 0)
