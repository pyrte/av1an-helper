"""Shared helper integration fixtures; contains no collected tests."""
from __future__ import annotations
import unittest
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from av1an_helper_core import grain as helper_grain
from av1an_helper_core import media as helper_media
from tests.support.paths import HELPER_SCRIPT


class HelperIntegrationCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = [tool for tool in ["av1an", "ffmpeg", "ffprobe", "aomenc", "SvtAv1EncApp"] if not shutil.which(tool)]
        if missing:
            raise unittest.SkipTest("Missing tools: " + ", ".join(missing))
        cls.temp = tempfile.TemporaryDirectory(prefix="av1an-helper-tests-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.script = Path(HELPER_SCRIPT).resolve()
        subtitle = cls.root / "subtitles.srt"
        subtitle.write_text("1\n00:00:00,100 --> 00:00:01,700\nPreserved subtitle\n", encoding="utf-8")
        attachment = cls.root / "notes.txt"
        attachment.write_text("Preserve this attachment.\n", encoding="utf-8")
        chapters = cls.root / "chapters.ffmeta"
        chapters.write_text(";FFMETADATA1\ntitle=Test movie\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=First\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=1000\nEND=2000\ntitle=Second\n", encoding="utf-8")
        cls.source = cls.root / "input with spaces.mkv"
        command = ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x192:rate=24:duration=2"]
        # Distinct sine frequencies per speaker let us verify actual channel order.
        for layout, frequencies in [("mono", [440]), ("stereo", [550, 660]),
                                    ("5.1", [220, 330, 440, 55, 550, 660]),
                                    ("7.1", [220, 330, 440, 55, 550, 660, 770, 880])]:
            rate = 44100 if layout == "mono" else 48000
            expressions = "|".join(f"0.05*sin(2*PI*{frequency}*t)" for frequency in frequencies)
            command += ["-f", "lavfi", "-i", f"aevalsrc={expressions}:s={rate}:d=2:c={layout}"]
        command += ["-i", str(subtitle), "-f", "ffmetadata", "-i", str(chapters)]
        for index in range(6):
            command += ["-map", str(index)]
        command += ["-map_metadata", "6", "-map_chapters", "6", "-c:v", "ffv1", "-c:a", "flac", "-c:s", "srt",
                    "-attach", str(attachment), "-metadata:s:t:0", "mimetype=text/plain", "-metadata:s:t:0", "filename=notes.txt"]
        for index, language in enumerate(["eng", "fra", "jpn", "deu"]):
            command += [f"-metadata:s:a:{index}", f"language={language}", f"-metadata:s:a:{index}", f"title=Track {index} soundtrack",
                        f"-disposition:a:{index}", "default" if index == 1 else "forced" if index == 2 else "0"]
        command += ["-y", str(cls.source)]
        cls.run_command(command)
        cls.info = helper_media.probe(cls.source, shutil.which("ffprobe"))
        cls.simple = cls.root / "simple.mkv"
        cls.run_command(["ffmpeg", "-v", "error", "-i", str(cls.source), "-map", "0:v", "-map", "0:a:1", "-map_chapters", "-1", "-c", "copy", "-y", str(cls.simple)])
        cls.silent = cls.root / "no audio.mkv"
        cls.run_command(["ffmpeg", "-v", "error", "-i", str(cls.source), "-map", "0:v", "-map_chapters", "-1", "-c", "copy", "-y", str(cls.silent)])

    @classmethod
    def run_command(cls, command, expected=0):
        result = subprocess.run(command, capture_output=True, text=True, timeout=180)
        if result.returncode != expected:
            raise AssertionError(f"Command returned {result.returncode}, expected {expected}:\n{result.stdout[-4000:]}\n{result.stderr[-8000:]}")
        return result

    def encode(self, name, encoder="svt-av1", mode="crf", source=None, extension=".mkv", audio="opus", extra=()):
        output = self.root / (name + extension)
        command = [sys.executable, str(self.script), "-i", str(source or self.source), "-o", str(output),
                   "--encoder", encoder, "--speed", "12" if encoder == "svt-av1" else "6", "--mode", mode,
                   "--audio", audio, "--workers", "1", "--keep-temp"]
        command += ["--crf", "35"] if mode == "crf" else ["--video-bitrate", "400"]
        self.run_command(command + list(extra))
        return output

    def assert_video_packets(self, output):
        result = self.run_command(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "json", str(output)])
        self.assertEqual(json.loads(result.stdout)["streams"][0]["nb_read_packets"], "48")

    def assert_surround_channel_order(self, output):
        # Decode 0.5 seconds after pre-roll; estimate each channel's fundamental
        # from positive zero crossings. This catches swapped channels despite
        # unchanged channel count and layout tags.
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(output), "-ss", "0.5", "-t", "0.5", "-map", "0:a:3", "-f", "f32le", "-c:a", "pcm_f32le", "-"])
        values = struct.unpack(f"<{len(raw) // 4}f", raw)
        expected = [220, 330, 440, 55, 550, 660, 770, 880]
        for channel, frequency in enumerate(expected):
            samples = values[channel::8]
            crossings = sum(left <= 0 < right for left, right in zip(samples, samples[1:]))
            self.assertAlmostEqual(crossings / (len(samples) / 48000), frequency, delta=8, msg=f"Channel {channel} was reordered")

    def font_source(self):
        source = self.root / "with font.mkv"
        if not source.exists():
            font = self.root / "fixture.ttf"
            # A synthetic sfnt header is enough to exercise container font
            # classification; this test does not render the font.
            font.write_bytes(bytes.fromhex("000100000000000000000000"))
            self.run_command(["ffmpeg", "-v", "error", "-i", str(self.source), "-map", "0", "-c", "copy",
                              "-attach", str(font), "-metadata:s:t:1", "mimetype=application/x-truetype-font",
                              "-metadata:s:t:1", "filename=fixture.ttf", "-y", str(source)])
        return source

    def retained_fixture(self, name):
        output = self.encode(name + "-reference", source=self.font_source(), extra=("--audio-tracks", "2"))
        old_work = next(self.root.glob(f".{name}-reference.encode-*"))
        retained = self.root / (name + "-retained")
        retained.mkdir()
        shutil.copy2(output, retained / "encoded.mkv")
        shutil.copy2(old_work / "selected-input.mkv", retained / "selected-input.mkv")
        (retained / "chunk-stats.log").write_text("Keep completed chunk statistics.\n")
        return retained

    def file_hashes(self, directory):
        return {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in directory.iterdir() if path.is_file()}

    def packet_hashes(self, path):
        result = self.run_command(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v", "-map", "0:a",
                                   "-c", "copy", "-f", "streamhash", "-hash", "sha256", "-"])
        return result.stdout

    def recovery_arguments(self, retained, output):
        return ["-i", str(retained / "selected-input.mkv"), "-o", str(output),
                "--recover-workdir", str(retained), "--audio", "opus"]

    def make_mkvmerge_shim(self, directory):
        directory.mkdir()
        real = shutil.which("mkvmerge")
        if not real:
            self.skipTest("mkvmerge is needed for crash/resume tests")
        shim = directory / "mkvmerge"
        shim.write_text(f'''#!{sys.executable}
import os, sys
args = sys.argv[1:]
mode = os.environ.get("AV1AN_HELPER_TEST_MKV_FAILURE")
is_concat = any(a.startswith("@") for a in args) or any("group_output_" in a or "encoded.mkv" in a for a in args)
if mode == "startup" or (mode == "concat" and is_concat):
    print("terminate called after throwing an instance of 'std::runtime_error'\\n  what(): locale::facet::_S_create_c_locale name not valid", file=sys.stderr)
    sys.exit(2)
os.execv({real!r}, ["mkvmerge", *args])
''')
        shim.chmod(0o755)
        return directory

    def grain_source(self):
        path = self.root / "grain source with metadata.mkv"
        if not path.exists():
            # Large flat areas allow native noise modeling; the luminance jump
            # at frame 24 also supplies two visibly different scenes.
            self.run_command(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                              "nullsrc=s=320x192:r=24:d=2,geq=lum='96+32*X/W+80*gte(N,24)':cb=128:cr=128,noise=alls=18:allf=t+u:all_seed=1234",
                              "-i", str(self.source), "-map", "0:v", "-map", "1:a", "-map", "1:s", "-map", "1:t",
                              "-map_metadata", "1", "-map_chapters", "1", "-c", "copy", "-c:v", "ffv1", "-y", str(path)])
        return path

    def assert_grain_decode(self, output, count=48, active=True, bit_depth=10):
        info = helper_grain.grain_signaling(output, shutil.which("ffmpeg"), frames=count)
        self.assertEqual(info["sequence_headers"], info["enabled_sequence_headers"])
        if active:
            self.assertGreater(info["active_frame_headers"], 0)
        digests = []
        for grain in (0, 1):
            result = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-c:v", "libdav1d", "-filmgrain", str(grain),
                                     "-i", str(output), "-map", "0:v:0", "-pix_fmt", "yuv420p10le" if bit_depth == 10 else "yuv420p",
                                     "-f", "rawvideo", "-"], capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            expected_bytes = count * 320 * 192 * 3 // 2 * (2 if bit_depth == 10 else 1)
            self.assertEqual(len(result.stdout), expected_bytes)
            digests.append(hashlib.sha256(result.stdout).hexdigest())
        if active:
            self.assertNotEqual(*digests)
        return info
