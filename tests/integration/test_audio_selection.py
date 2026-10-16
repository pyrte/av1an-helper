"""Audio Selection integration contracts."""
from __future__ import annotations
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from av1an_helper_core import media, retained
from tests.support.paths import SCRIPT
from tests.support.audio_selection import audio_track, probe_info


class SelectionIntegration(unittest.TestCase):
    def setUp(self):
        for executable in ("av1an", "ffmpeg", "ffprobe", "SvtAv1EncApp"):
            if not shutil.which(executable):
                self.skipTest("Missing " + executable)
        self.temp = tempfile.TemporaryDirectory(prefix="av1an-selection-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()

    def command(self, args, expected=0):
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
        self.assertEqual(result.returncode, expected, result.stdout[-4000:] + result.stderr[-6000:])
        return result

    def source(self, name, tracks):
        path = self.inputs / name
        command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=192x112:rate=24:duration=0.5"]
        for _, _, frequency in tracks:
            command += ["-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=48000:duration=0.5"]
        command += ["-map", "0:v"]
        for index in range(len(tracks)):
            command += ["-map", f"{index + 1}:a"]
        command += ["-c:v", "ffv1", "-c:a", "flac"]
        for index, (title, language, _) in enumerate(tracks):
            command += [f"-metadata:s:a:{index}", f"title={title}", f"-metadata:s:a:{index}", f"language={language}",
                        f"-disposition:a:{index}", "0"]
        self.command(command + [str(path)])
        return path

    def batch_command(self, mode, indices, *extra):
        output = self.root / mode
        return [sys.executable, str(SCRIPT), "encode", str(self.inputs), "--output-dir", str(output),
                "--crf", "35", "--speed", "12", "--workers", "1", "--threads", "2",
                "--chunk-method", "hybrid", "--concat", "ffmpeg", "--audio", mode,
                "--audio-tracks", indices, "--keep-temp", *extra]

    def assert_output(self, mode, stem, expected):
        output = self.root / mode / (stem + ".av1.mkv")
        tracks = media.streams(media.probe(output, shutil.which("ffprobe")), "audio")
        self.assertEqual([(track["tags"]["title"], track["tags"]["language"]) for track in tracks],
                         [(title, language) for title, language, _ in expected])
        self.assertEqual([track["codec_name"] for track in tracks], ["flac" if mode == "copy" else "opus"] * len(expected))
        # Frequencies verify the selected content/order as well as its metadata.
        for index, (_, _, frequency) in enumerate(expected):
            self.command(["ffmpeg", "-v", "error", "-i", str(output), "-ss", "0.1", "-t", "0.25",
                          "-map", f"0:a:{index}", "-ac", "1", "-ar", "48000", "-f", "f32le",
                          str(self.root / "sample.raw"), "-y"])
            values = (self.root / "sample.raw").read_bytes()
            samples = struct.unpack(f"<{len(values) // 4}f", values)
            crossings = sum(left <= 0 < right for left, right in zip(samples, samples[1:]))
            self.assertAlmostEqual(crossings / (len(samples) / 48000), frequency, delta=12)
        return output

    def assert_mapping(self, mode, stem, expected):
        work = next((self.root / mode).glob(f".{stem}.av1.encode-*"))
        state = json.loads((work / retained.MANIFEST_NAME).read_text())
        self.assertEqual(state["audio_mapping"], expected)
        self.assertEqual(state["original"]["audio"]["tracks"], expected)
        return work

    def test_reordering_and_removed_indices_copy_and_opus(self):
        english = ("English Main", "eng", 440)
        japanese = ("Japanese Main", "jpn", 660)
        self.source("01.mkv", [japanese, english])
        self.source("02.mkv", [english])
        before = set(self.root.rglob("*"))
        preview = self.command(self.batch_command("copy", "1", "--dry-run"))
        self.assertEqual(before, set(self.root.rglob("*")))
        self.assertIn("title match -> audio 0", preview.stdout)
        self.assertIn("-map 0:a:0", preview.stdout)
        for mode in ("copy", "opus"):
            with self.subTest(mode=mode):
                self.command(self.batch_command(mode, "1"))
                self.assert_output(mode, "01", [english])
                self.assert_output(mode, "02", [english])
                self.assert_mapping(mode, "01", [1])
                work = self.assert_mapping(mode, "02", [0])
                # Resume must use the saved resolved selection, not the batch reference.
                self.command([sys.executable, str(SCRIPT), "resume", str(work), "--concat", "ffmpeg",
                              "-o", str(self.root / (mode + "-resumed.mkv"))])
                resumed = media.streams(media.probe(self.root / (mode + "-resumed.mkv"), shutil.which("ffprobe")), "audio")
                self.assertEqual([track["tags"]["title"] for track in resumed], [english[0]])

    def test_partial_language_fallback_copy_and_opus(self):
        japanese = ("Japanese Main", "jpn", 660)
        english = ("English Main", "eng", 440)
        commentary = ("English Commentary", "eng", 880)
        alternate = ("English Alternate", "eng", 550)
        self.source("01.mkv", [english, japanese])
        self.source("02.mkv", [commentary, japanese, alternate])
        self.source("03.mkv", [japanese, english])
        for mode in ("copy", "opus"):
            with self.subTest(mode=mode):
                result = self.command(self.batch_command(mode, "1,0"))
                self.assertIn("language fallback 'eng'", result.stdout)
                self.assert_output(mode, "01", [japanese, english])
                self.assert_output(mode, "02", [japanese, commentary, alternate])
                self.assert_output(mode, "03", [japanese, english])
                self.assert_mapping(mode, "02", [1, 0, 2])
                self.assert_mapping(mode, "03", [0, 1])
