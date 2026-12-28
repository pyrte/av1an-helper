"""Release builds must come from their tag and contain a runnable full package."""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import zipfile

from tests.support.paths import ROOT

spec = importlib.util.spec_from_file_location("build_release", ROOT / "tools/build-release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repository = self.root / "source"
        self.repository.mkdir()
        shutil.copy2(ROOT / "av1an_helper.py", self.repository / "av1an_helper.py")
        shutil.copytree(ROOT / "av1an_helper_core", self.repository / "av1an_helper_core",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (self.repository / "README.md").write_text("# Fixture\n\n[Archive](docs/archive/README.md)\n")
        (self.repository / "tools").mkdir()
        shutil.copy2(ROOT / "tools/test_scenes.py", self.repository / "tools/test_scenes.py")
        (self.repository / "docs").mkdir()
        shutil.copy2(ROOT / "docs/test-scenes.md", self.repository / "docs/test-scenes.md")
        self.git("init", "-q")
        self.git("config", "user.name", "Release test")
        self.git("config", "user.email", "release-test@example.invalid")
        self.git("add", ".")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "Fixture")
        self.git("tag", "v0.0.0-test")

    def git(self, *arguments):
        return subprocess.run(["git", "-C", str(self.repository), *arguments], check=True,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_archive_is_deterministic_and_ignores_working_tree_changes(self):
        (self.repository / "av1an_helper_core/audio_selection.py").write_text("broken dirty source\n")
        (self.repository / "untracked.txt").write_text("not part of the tag\n")
        first, first_hash = release.build_release(self.repository, "v0.0.0-test", self.root / "first")
        second, second_hash = release.build_release(self.repository, "v0.0.0-test", self.root / "second")
        self.assertEqual(first_hash, second_hash)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with zipfile.ZipFile(first) as bundle:
            paths = bundle.namelist()
            self.assertIn("av1an-helper-v0.0.0-test/av1an_helper.py", paths)
            self.assertNotIn("av1an-helper-v0.0.0-test/av1an_helper2.py", paths)
            self.assertIn("av1an-helper-v0.0.0-test/av1an_helper_core/audio_selection.py", paths)
            self.assertIn("av1an-helper-v0.0.0-test/av1an_helper_core/test_scenes.py", paths)
            self.assertIn("av1an-helper-v0.0.0-test/tools/test_scenes.py", paths)
            self.assertIn("av1an-helper-v0.0.0-test/docs/test-scenes.md", paths)
            self.assertFalse(any("__pycache__" in path or "untracked.txt" in path for path in paths))
            self.assertIn("/blob/v0.0.0-test/docs/archive/README.md", bundle.read("av1an-helper-v0.0.0-test/README.md").decode())
        self.assertIn(first_hash, first.with_suffix(".zip.sha256").read_text())

    def test_non_tag_ref_is_rejected(self):
        with self.assertRaises(ValueError):
            release.build_release(self.repository, "main", self.root / "output")

    def test_missing_runtime_module_blocks_publication(self):
        (self.repository / "av1an_helper_core/audio_selection.py").unlink()
        self.git("add", ".")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "Incomplete package")
        self.git("tag", "v0.0.1-test")
        output = self.root / "output"
        with self.assertRaisesRegex(ValueError, "audio_selection.py"):
            release.build_release(self.repository, "v0.0.1-test", output)
        self.assertFalse(output.exists())
