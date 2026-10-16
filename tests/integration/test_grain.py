"""Grain integration regressions."""
from __future__ import annotations
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
import shutil
import subprocess
import sys
from unittest.mock import patch
from av1an_helper_core import cli as helper_cli
from av1an_helper_core import encoders as helper_encoders
from av1an_helper_core import grain as helper_grain
from av1an_helper_core import media as helper_media
from av1an_helper_core import workflows as helper_workflows
from tests.support.helper_integration import HelperIntegrationCase as _HelperIntegrationCase


class GrainIntegration(_HelperIntegrationCase):
    def test_26_grain_matrix_both_encoders_modes_denoisers_and_depths(self):
        for encoder in ("svt-av1", "libaom"):
            for mode in ("crf", "vbr"):
                for denoise in (0, 1):
                    for depth in (8, 10):
                        with self.subTest(encoder=encoder, mode=mode, denoise=denoise, depth=depth):
                            output = self.encode(f"grain-{encoder}-{mode}-{denoise}-{depth}", encoder=encoder, mode=mode,
                                                 source=self.grain_source(), audio="copy", extra=("--speed", "6", "--film-grain", "8",
                                                 "--film-grain-denoise", str(denoise), "--pix-format", "yuv420p" if depth == 8 else "yuv420p10le"))
                            self.assert_grain_decode(output, bit_depth=depth)
                            self.assert_video_packets(output)
                            metadata = helper_media.probe(output, shutil.which("ffprobe"))
                            self.assertEqual(len(metadata["chapters"]), 2)
                            helper_media.verify_attachments(self.info, metadata)
                            self.assertEqual(len(helper_media.streams(metadata, "subtitle")), 1)

    def test_27_grain_clean_and_short_unmodellable_sources(self):
        clean = self.root / "grain clean.mkv"
        short = self.root / "grain short.mkv"
        self.run_command(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=gray:s=320x192:r=24:d=2", "-c:v", "ffv1", "-y", str(clean)])
        self.run_command(["ffmpeg", "-v", "error", "-i", str(clean), "-frames:v", "4", "-c:v", "ffv1", "-y", str(short)])
        for encoder in ("svt-av1", "libaom"):
            for source, count in ((clean, 48), (short, 4), (self.silent, 48)):
                with self.subTest(encoder=encoder, source=source):
                    output = self.encode(f"grain-clean-{encoder}-{source.stem}", source=source, encoder=encoder, audio="copy",
                                         extra=("--speed", "6", "--film-grain", "8"))
                    info = self.assert_grain_decode(output, count=count, active=False)
                    if source == clean:
                        self.assertEqual(info["active_frame_headers"], 0)

    def test_28_grain_multichunk_selection_containers_and_recovery(self):
        original = helper_encoders.build_command
        def force_chunks(*args):
            return original(*args) + ["--split-method", "none", "--force-keyframes", "2,4,24"]
        for encoder in ("svt-av1", "libaom"):
            for concat in ("auto", "ffmpeg"):
                name = f"grain-chunks-{encoder}-{concat}"
                args = ["-i", str(self.grain_source()), "-o", str(self.root / (name + ".mkv")), "--encoder", encoder,
                        "--speed", "6", "--mode", "vbr", "--video-bitrate", "400", "--workers", "2", "--threads", "2",
                        "--film-grain", "8", "--film-grain-denoise", "1", "--audio", "opus", "--audio-tracks", "2,0",
                        "--concat", concat, "--keep-temp"]
                stdout, stderr = io.StringIO(), io.StringIO()
                with patch.object(helper_workflows, "build_command", side_effect=force_chunks), redirect_stdout(stdout), redirect_stderr(stderr):
                    status = helper_cli.main(args)
                self.assertEqual(status, 0, stderr.getvalue() + stdout.getvalue())
                output = self.root / (name + ".mkv")
                work = next(self.root.glob("." + name + ".encode-*"))
                chunks = json.loads((work / "av1an" / "chunks.json").read_text())
                self.assertGreaterEqual(len(chunks), 3)
                for chunk in sorted((work / "av1an" / "encode").glob("*.ivf")):
                    self.assertGreater(helper_grain.grain_signaling(chunk, shutil.which("ffmpeg"))["enabled_sequence_headers"], 0)
                self.assert_grain_decode(output)
                audio = helper_media.streams(helper_media.probe(output, shutil.which("ffprobe")), "audio")
                self.assertEqual([track["channels"] for track in audio], [6, 1])
                # Repair intentionally dropped auxiliaries from a grain encode.
                retained = self.root / (name + "-retained")
                retained.mkdir()
                shutil.copy2(work / "selected-input.mkv", retained / "selected-input.mkv")
                self.run_command(["ffmpeg", "-v", "error", "-i", str(output), "-map", "0:v", "-map", "0:a",
                                  "-map_chapters", "-1", "-c", "copy", "-y", str(retained / "encoded.mkv")])
                before = self.file_hashes(retained)
                recovered = self.root / (name + "-recovered.mkv")
                packets = self.packet_hashes(retained / "encoded.mkv")
                with patch.object(helper_workflows, "run_av1an", side_effect=AssertionError("Recovery encoded")), redirect_stdout(io.StringIO()):
                    self.assertEqual(helper_cli.main(["-i", str(retained / "selected-input.mkv"), "-o", str(recovered),
                                                  "--recover-workdir", str(retained), "--audio", "opus"]), 0)
                self.assertEqual(self.file_hashes(retained), before)
                self.assertEqual(self.packet_hashes(recovered), packets)
                self.assert_grain_decode(recovered)
        # WebM/MP4 need compatible auxiliary tracks, unlike the MKV fixture.
        simple = self.root / "grain simple.mkv"
        self.run_command(["ffmpeg", "-v", "error", "-i", str(self.grain_source()), "-map", "0:v", "-map", "0:a:1",
                          "-map_chapters", "-1", "-c", "copy", "-y", str(simple)])
        for extension in (".webm", ".mp4"):
            output = self.encode("grain-container" + extension, source=simple, extension=extension,
                                 extra=("--speed", "6", "--film-grain", "8"))
            self.assert_grain_decode(output)

    def test_29_grain_resume_reuses_chunks_without_preflight_or_encoders(self):
        output = self.encode("grain-resume-base", source=self.grain_source(), audio="copy",
                             extra=("--speed", "6", "--film-grain", "8", "--audio-tracks", "1"))
        work = next(self.root.glob(".grain-resume-base.encode-*"))
        source = work / "selected-input.mkv"
        before = self.file_hashes(work / "av1an" / "encode")
        resumed = self.root / "grain-resumed.mkv"
        args = ["-i", str(source), "-o", str(resumed), "--resume-workdir", str(work), "--speed", "6", "--crf", "35",
                "--film-grain", "8", "--workers", "1"]
        shim_dir = self.root / "grain-resume-encoder-shim"
        shim_dir.mkdir()
        shim = shim_dir / "SvtAv1EncApp"
        real = shutil.which("SvtAv1EncApp")
        shim.write_text(f'''#!{sys.executable}
import os, sys
if "--help" in sys.argv or "--version" in sys.argv:
    os.execv({real!r}, ["SvtAv1EncApp", *sys.argv[1:]])
print("Grain resume incorrectly invoked an encoder", file=sys.stderr)
sys.exit(99)
''')
        shim.chmod(0o755)
        with patch.dict(os.environ, {"PATH": str(shim_dir) + os.pathsep + os.environ["PATH"]}), \
             patch.object(helper_workflows, "grain_preflight", side_effect=AssertionError("Resume preflight encoded")), redirect_stdout(io.StringIO()):
            self.assertEqual(helper_cli.main(args), 0)
        self.assertEqual(self.file_hashes(work / "av1an" / "encode"), before)
        self.assertEqual(self.packet_hashes(resumed), self.packet_hashes(output))
        self.assert_grain_decode(resumed)
        wrong = self.run_command([sys.executable, str(self.script), *args, "-o", str(self.root / "grain-wrong-resume.mkv"),
                                  "--film-grain-denoise", "1"], expected=1)
        self.assertIn("Resume video settings differ", wrong.stderr)

    def test_30_grain_directory_cache_and_dry_run(self):
        source = self.root / "grain directory"
        source.mkdir()
        for name in ("first.mkv", "second.mkv"):
            shutil.copy2(self.grain_source(), source / name)
        before = self.file_hashes(source)
        output = self.root / "grain batch output"
        args = [sys.executable, str(self.script), "--input-dir", str(source), "--output-dir", str(output), "--speed", "6",
                "--crf", "35", "--film-grain", "8", "--workers", "1", "--audio-tracks", "1"]
        dry = self.run_command(args + ["--dry-run"])
        self.assertIn("native grain capability preflight", dry.stdout)
        self.assertFalse(output.exists())
        self.assertEqual(self.file_hashes(source), before)
        result = self.run_command(args)
        self.assertIn("2 succeeded, 0 failed", result.stdout)
        self.assertEqual(result.stdout.count("Checking native film grain encoding"), 1)
        self.assertIn("reuse successful capability check", result.stdout)
        self.assertEqual(self.file_hashes(source), before)
        for name in ("first.av1.mkv", "second.av1.mkv"):
            self.assert_grain_decode(output / name)

    def test_31_grain_unavailable_or_ignored_native_controls_protect_output(self):
        for encoder in ("svt-av1", "libaom"):
            binary = "SvtAv1EncApp" if encoder == "svt-av1" else "aomenc"
            for ignored in ((False, True) if encoder == "svt-av1" else (False,)):
                with self.subTest(encoder=encoder, ignored=ignored):
                    shim_dir = self.root / f"grain-unavailable-{encoder}-{ignored}"
                    shim_dir.mkdir()
                    shim = shim_dir / binary
                    real = shutil.which(binary)
                    shim.write_text(f'''#!{sys.executable}
import os, sys
args = sys.argv[1:]
if "--help" in args or "--version" in args:
    os.execv({real!r}, [{binary!r}, *args])
if {ignored!r}:
    for flag in ("--film-grain", "--film-grain-denoise"):
        if flag in args:
            index = args.index(flag)
            del args[index:index + 2]
    os.execv({real!r}, [{binary!r}, *args])
print("Grain control not compiled into this build", file=sys.stderr)
sys.exit(99)
''')
                    shim.chmod(0o755)
                    protected = self.root / f"grain-protected-{encoder}-{ignored}.mkv"
                    protected.write_bytes(b"Keep previous output")
                    env = os.environ.copy()
                    env["PATH"] = str(shim_dir) + os.pathsep + env["PATH"]
                    result = subprocess.run([sys.executable, str(self.script), "-i", str(self.grain_source()), "-o", str(protected),
                                             "--encoder", encoder, "--speed", "6", "--crf", "35", "--film-grain", "8", "--overwrite"],
                                            env=env, capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("Film grain preflight failed before video encoding", result.stderr)
                    self.assertNotIn("Scene detection", result.stdout + result.stderr)
                    self.assertEqual(protected.read_bytes(), b"Keep previous output")

    def test_32_grain_bounds_and_missing_final_signaling_protect_output(self):
        for encoder in ("svt-av1", "libaom"):
            for level in (1, 50):
                with self.subTest(encoder=encoder, level=level):
                    output = self.encode(f"grain-boundary-{encoder}-{level}", encoder=encoder, source=self.grain_source(), audio="copy",
                                         extra=("--speed", "6", "--film-grain", str(level)))
                    self.assert_grain_decode(output, active=False)
        baseline = self.encode("grain-off-valid", source=self.grain_source(), audio="copy")
        protected = self.root / "grain-missing-final.mkv"
        protected.write_bytes(b"Existing output must survive verification failure")
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(helper_workflows, "finalize_metadata", return_value=baseline), redirect_stdout(stdout), redirect_stderr(stderr):
            status = helper_cli.main(["-i", str(self.grain_source()), "-o", str(protected), "--speed", "6", "--crf", "35",
                                  "--film-grain", "8", "--overwrite"])
        self.assertEqual(status, 1)
        self.assertIn("lacks requested film grain signaling", stderr.getvalue())
        self.assertEqual(protected.read_bytes(), b"Existing output must survive verification failure")
