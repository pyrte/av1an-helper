#!/usr/bin/env python3
"""New CLI and manifest contracts; add --integration for real workflows."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from av1an_helper_core import cli, encoders, legacy, media, planning, retained, storage, workflows
from av1an_helper_core.models import EncodeError, RecoverRequest, ResumeRequest, replace_config

INTEGRATION = "--integration" in sys.argv
if INTEGRATION:
    sys.argv.remove("--integration")
SCRIPTS = (Path(__file__).with_name("av1an_helper.py"), Path(__file__).with_name("av1an_helper2.py"))


class CliUnits(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "source.mkv"
        self.output = self.root / "output.mkv"
        self.source.write_bytes(b"source")
        self.info = {"streams": [{"index": 0, "codec_type": "video", "codec_name": "ffv1", "width": 192, "height": 108},
                                 {"index": 1, "codec_type": "audio", "codec_name": "flac", "channels": 2,
                                  "channel_layout": "stereo", "sample_rate": "48000"}], "format": {"duration": "1"}}

    def job(self, *args):
        return planning.plan_request(cli.parse_request(["encode", str(self.source), "-o", str(self.output), *args])).jobs[0]

    def quiet_main(self, args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return cli.main(args)

    def prepared_state(self, *args, selected=False):
        config = self.job("--crf", "28.00", *args, *( ["--audio-tracks", "0"] if selected else []))
        work = self.root / ".output.encode-test"
        work.mkdir()
        retained.begin_state(work, config, self.info, {})
        prepared = config
        if selected:
            selected_input = work / "selected-input.mkv"
            selected_input.write_bytes(b"selected")
            prepared = replace_config(config, input=selected_input, audio_tracks=None)
        retained.prepare_state(work, prepared, self.info)
        return config, work, prepared

    def resolve(self, request):
        with patch.object(retained, "probe", return_value=self.info), patch.object(shutil, "which", return_value="/ffprobe"):
            return retained.resolve_reuse(request)

    def test_canonical_legacy_encoder_and_audio_command_equivalence(self):
        for encoder in ("svt-av1", "libaom"):
            for mode, rate in (("crf", ["--crf", "28"]), ("vbr", ["--video-bitrate", "1700"])):
                with self.subTest(encoder=encoder, mode=mode):
                    common = ["--encoder", encoder, "--audio", "opus", "--audio-bitrate", "192k",
                              "--audio-tracks", "0", "--workers", "3", "--threads", "4", "--film-grain", "8", "--concat", "ffmpeg"]
                    old = legacy.plan_jobs(legacy.make_parser().parse_args([
                        "-i", str(self.source), "-o", str(self.output), "--mode", mode, *rate, *common,
                        "--pix-format", "yuv420p", "--film-grain-denoise", "1"]))[0]
                    new = self.job(*rate, *common, "--bit-depth", "8", "--grain-denoise")
                    self.assertEqual(old, new)
                    self.assertEqual(encoders.build_command(old, self.info, {"av1an": "/av1an"}, self.root),
                                     encoders.build_command(new, self.info, {"av1an": "/av1an"}, self.root))

    def test_legacy_mode_rejection_and_canonical_inference(self):
        with self.assertRaisesRegex(EncodeError, "requires --crf"):
            legacy.plan_jobs(legacy.make_parser().parse_args([
                "-i", str(self.source), "-o", str(self.output), "--video-bitrate", "1700"]))
        self.assertEqual(self.job("--video-bitrate", "1700").mode, "vbr")
        self.assertEqual(self.job("--encoder", "libaom", "--crf", "28").speed, 4)
        self.assertEqual(self.job("--crf", "28").speed, 6)

    def test_rate_control_is_required_and_exclusive(self):
        for options in ([], ["--crf", "28", "--video-bitrate", "1700"]):
            with self.subTest(options=options), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                cli.parse_request(["encode", str(self.source), "-o", str(self.output), *options])
            self.assertEqual(caught.exception.code, 2)

    def test_audio_transcode_remap_and_denoise_require_explicit_choices(self):
        for options, message in ((["--audio-bitrate", "192k"], "requires --audio opus"),
                                 (["--opus-remap-surround"], "requires --audio opus"),
                                 (["--grain-denoise"], "requires positive --film-grain")):
            with self.subTest(options=options), self.assertRaisesRegex(EncodeError, message):
                self.job("--crf", "28", *options)
        config = self.job("--crf", "28")
        self.assertEqual(config.audio, "copy")
        self.assertFalse(config.opus_remap_surround)
        self.assertFalse(config.film_grain_denoise)
        self.assertFalse(config.vmaf)

    def test_worker_auto_alias_and_explicit_encoder_threads(self):
        for value in ("auto", "AUTO", "0"):
            self.assertEqual(self.job("--crf", "28", "--workers", value, "--threads", "7").execution.workers, 0)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.parse_request(["encode", str(self.source), "-o", str(self.output), "--crf", "28", "--workers", "-1"])
        with self.assertRaisesRegex(EncodeError, "1 and 64"):
            self.job("--crf", "28", "--threads", "65")

    def test_explicit_output_intent_and_legacy_inference(self):
        directory = self.root / "videos.v2"
        request = cli.parse_request(["encode", str(self.source), "--output-dir", str(directory), "--crf", "28"])
        self.assertEqual(planning.plan_request(request).jobs[0].output, directory / "source.av1.mkv")
        self.assertFalse(directory.exists())
        with self.assertRaisesRegex(EncodeError, "extension"):
            planning.plan_request(cli.parse_request(["encode", str(self.source), "-o", str(self.root / "extensionless"), "--crf", "28"]))
        old = legacy.plan_jobs(legacy.make_parser().parse_args([
            "-i", str(self.source), "-o", str(self.root / "extensionless"), "--crf", "28"]))[0]
        self.assertEqual(old.output, self.root / "extensionless" / "source.av1.mkv")
        with self.assertRaisesRegex(EncodeError, "requires an output directory"):
            planning.plan_request(cli.parse_request(["encode", str(self.root), "-o", str(self.output), "--crf", "28"]))

    def test_parsing_has_no_filesystem_access_or_filename_based_routing(self):
        with patch.object(Path, "is_file", side_effect=AssertionError("parse read files")), \
             patch.object(Path, "is_dir", side_effect=AssertionError("parse read directories")), \
             patch.object(Path, "resolve", side_effect=AssertionError("parse resolved paths")):
            request = cli.parse_request(["encode", "-o", "result.mkv", "--crf", "28", "--", "--vmaf-only"])
            self.assertEqual(request.source.path, Path("--vmaf-only"))
            request = cli.parse_request(["-i", "vmaf", "-o", "result.mkv", "--crf", "28"])
            self.assertEqual(request.source.path, Path("vmaf"))

    def test_command_scopes_reject_irrelevant_options(self):
        self.output.write_bytes(b"distorted")
        for args in (["vmaf", str(self.source), str(self.output), "--crf", "28"],
                     ["recover", str(self.root), "--audio", "opus"],
                     ["resume", str(self.root), "--film-grain", "8"],
                     ["encode", str(self.source), "-o", str(self.output), "--crf", "28", "--mode", "crf"]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                cli.parse_request(args)
            self.assertEqual(caught.exception.code, 2)
        with self.assertRaisesRegex(EncodeError, "require --vmaf"):
            cli.parse_request(["recover", str(self.root), "--vmaf-threads", "2"])
        for options in (["--output-suffix", "_new"], ["--output-format", "mp4"],
                        ["--input-dir", str(self.source)]):
            with self.subTest(legacy_options=options), self.assertRaises(EncodeError):
                input_args = [] if options[0] == "--input-dir" else ["-i", str(self.source)]
                planning.plan_request(cli.parse_request([*input_args, "-o", str(self.output),
                                                         "--vmaf-only", *options]))
        self.assertEqual(planning.plan_request(cli.parse_request([
            "-i", str(self.source), "-o", str(self.output), "--vmaf-only", "--output-format", "mkv"])).jobs[0].operation, "vmaf")

    def test_short_and_full_help_discoverability_and_defaults(self):
        for flag, full in (("--help", False), ("--help-all", True)):
            output = io.StringIO()
            with redirect_stdout(output), self.assertRaises(SystemExit) as caught:
                cli.parse_request(["encode", flag])
            text = output.getvalue()
            self.assertEqual(caught.exception.code, 0)
            self.assertIn("--help-all", text)
            self.assertIn("--video-bitrate", text)
            self.assertEqual("--chunk-method" in text, full)
            self.assertEqual("--grain-denoise" in text, full)
            self.assertNotIn("default: None", text)

    def test_manifest_exact_round_trip_and_saved_selection(self):
        original, work, prepared = self.prepared_state("--audio", "opus", "--audio-bitrate", "192k", selected=True)
        resolved = self.resolve(ResumeRequest(work))
        job = planning.plan_request(resolved).jobs[0]
        self.assertEqual(job.input, prepared.input)
        self.assertEqual(job.reference_input, original.input)
        self.assertIsNone(job.audio_tracks)
        self.assertEqual(str(job.crf), "28.00")
        self.assertEqual(encoders.video_params(job), encoders.video_params(original))
        state = retained.read_state(work)
        self.assertEqual(state["audio_mapping"], [0])
        self.assertEqual(state["original"]["video"]["rate"]["value"], "28.00")
        self.assertEqual(retained.deserialize_config(state["prepared"]), prepared)

    def test_manifest_vbr_and_resource_round_trip(self):
        config = self.job("--video-bitrate", "1700", "--encoder", "libaom", "--workers", "7", "--threads", "4", "--bit-depth", "8")
        self.assertEqual(retained.deserialize_config(retained.serialize_config(config)), config)

    def test_manifest_source_identity_and_probe_changes_refuse_reuse(self):
        config, work, _ = self.prepared_state()
        with patch.object(retained, "probe", return_value={"streams": []}), patch.object(shutil, "which", return_value="/ffprobe"):
            with self.assertRaisesRegex(EncodeError, "probe changed"):
                retained.resolve_reuse(ResumeRequest(work))
        self.source.write_bytes(b"changed source")
        with self.assertRaisesRegex(EncodeError, "identity changed"):
            self.resolve(ResumeRequest(work))

    def test_corrupt_unknown_and_inconsistent_manifests_are_actionable(self):
        _, work, _ = self.prepared_state(selected=True)
        manifest = work / retained.MANIFEST_NAME
        good = json.loads(manifest.read_text())
        variants = []
        for key, value in (("schema_version", 2), ("schema_version", True), ("original", None),
                           ("prepared", None), ("workdir", str(self.root)), ("stage", ["complete"]),
                           ("stage", "unknown"), ("audio_mapping", [99])):
            variants.append({**good, key: value})
        changed = json.loads(json.dumps(good))
        changed["prepared"]["video"]["speed"] = 5
        variants.append(changed)
        changed = json.loads(json.dumps(good))
        changed["original"]["video"]["rate"]["value"] = "NaN"
        variants.append(changed)
        changed = json.loads(json.dumps(good))
        changed["prepared"]["execution"]["threads"] = True
        variants.append(changed)
        for data in variants:
            with self.subTest(data=data):
                manifest.write_text(json.dumps(data))
                with self.assertRaisesRegex(EncodeError, "--resume-workdir"):
                    self.resolve(ResumeRequest(work))
        manifest.write_text("{incomplete")
        with self.assertRaisesRegex(EncodeError, "--recover-workdir"):
            self.resolve(RecoverRequest(work))
        manifest.unlink()
        with self.assertRaisesRegex(EncodeError, "older workdir"):
            self.resolve(ResumeRequest(work))

    def test_reuse_output_container_override_and_grain_provenance(self):
        _, work, _ = self.prepared_state("--film-grain", "8", "--grain-denoise")
        request = cli.parse_request(["recover", str(work), "--vmaf", "-o", str(self.root / "new.mkv")])
        resolved = self.resolve(request)
        self.assertEqual(resolved.analysis.grain_provenance, (8, 1))
        self.assertEqual(resolved.settings.reference, self.source)
        with self.assertRaisesRegex(EncodeError, "container extension"):
            self.resolve(replace(request, output=self.root / "new.mp4"))

    def test_atomic_manifest_update_preserves_previous_valid_file(self):
        _, work, _ = self.prepared_state()
        manifest = work / retained.MANIFEST_NAME
        original = manifest.read_bytes()
        before = set(work.iterdir())
        with self.assertRaises(ValueError):
            storage.atomic_json(manifest, {"invalid": float("nan")})
        self.assertEqual(manifest.read_bytes(), original)
        self.assertEqual(set(work.iterdir()), before)


@unittest.skipUnless(INTEGRATION, "add --integration for real CLI and manifest workflows")
class CliIntegration(unittest.TestCase):
    def setUp(self):
        for executable in ("av1an", "ffmpeg", "ffprobe", "SvtAv1EncApp"):
            if not shutil.which(executable):
                self.skipTest("Missing " + executable)
        self.temp = tempfile.TemporaryDirectory(prefix="av1an-cli-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "input ['] ü.mkv"
        self.output = self.root / "encoded output.mkv"
        self.command(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=192x112:rate=24:duration=0.5",
                      "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=0.5",
                      "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=0.5",
                      "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "ffv1", "-c:a", "flac",
                      "-metadata:s:a:0", "title=First", "-metadata:s:a:1", "title=Second",
                      "-disposition:a:0", "0", "-disposition:a:1", "default", str(self.source)])

    def command(self, args, expected=0, cwd=None):
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180, cwd=cwd)
        self.assertEqual(result.returncode, expected, result.stdout[-4000:] + result.stderr[-6000:])
        return result

    def encode_args(self, *extra):
        return ["encode", str(self.source), "-o", str(self.output), "--crf", "35.00", "--speed", "12",
                "--workers", "1", "--threads", "2", "--chunk-method", "hybrid", "--concat", "ffmpeg", *extra]

    def failed_run(self):
        config = planning.plan_request(cli.parse_request(self.encode_args(
            "--audio", "opus", "--audio-tracks", "1,0", "--keep-temp"))).jobs[0]
        with patch.object(workflows, "publish", side_effect=EncodeError("simulated publication failure")), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = workflows.execute_job(config)
        self.assertEqual(result.exit_code, 1)
        self.assertFalse(result.media_published)
        self.assertIsNotNone(result.workdir)
        self.assertEqual(retained.read_state(result.workdir)["stage"], "failed")
        return result.workdir

    def quiet_main(self, args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return cli.main(args)

    def test_both_launchers_work_outside_repository_with_unicode_paths(self):
        external = self.root / "another working directory"
        external.mkdir()
        for index, script in enumerate(SCRIPTS):
            output = self.root / f"launcher {index}.mkv"
            args = self.encode_args("--audio", "opus", "--audio-tracks", "1", "--bit-depth", "8")
            args[args.index(str(self.output))] = str(output)
            self.command([sys.executable, str(script.resolve()), *args], cwd=external)
            info = media.probe(output, shutil.which("ffprobe"))
            self.assertEqual(media.streams(info, "video")[0]["codec_name"], "av1")
            self.assertEqual(media.streams(info, "video")[0]["pix_fmt"], "yuv420p")
            self.assertEqual(media.streams(info, "audio")[0]["tags"]["title"], "Second")
            self.assertFalse(list(self.root.glob(".launcher*.encode-*")))

    def test_canonical_dry_runs_create_no_media_reports_or_manifests(self):
        directory = self.root / "new directory.v2"
        before = set(self.root.rglob("*"))
        args = self.encode_args("--audio-tracks", "none", "--film-grain", "8", "--grain-denoise", "--vmaf", "--dry-run")
        self.assertEqual(self.quiet_main(args), 0)
        self.assertEqual(before, set(self.root.rglob("*")))
        self.command([sys.executable, str(SCRIPTS[1]), "encode", str(self.source), "--output-dir", str(directory),
                      "--crf", "35", "--speed", "12", "--dry-run"])
        self.assertFalse(directory.exists())

    def test_short_recovery_preserves_retained_files_and_never_encodes(self):
        work = self.failed_run()
        before = {item: hashlib.sha256(item.read_bytes()).hexdigest() for item in work.rglob("*") if item.is_file()}
        with patch.object(workflows, "run_av1an", side_effect=AssertionError("recovery encoded")), \
             patch.object(workflows, "audio_preflight", side_effect=AssertionError("recovery transcoded audio")), \
             patch.object(workflows, "prepare_selection", side_effect=AssertionError("recovery repeated selection")):
            self.assertEqual(self.quiet_main(["recover", str(work), "-o", str(self.output)]), 0)
        self.assertEqual(before, {item: hashlib.sha256(item.read_bytes()).hexdigest() for item in work.rglob("*") if item.is_file()})
        info = media.probe(self.output, shutil.which("ffprobe"))
        self.assertEqual([track["tags"]["title"] for track in media.streams(info, "audio")], ["Second", "First"])
        self.assertEqual([track["codec_name"] for track in media.streams(info, "audio")], ["opus", "opus"])

    def test_short_resume_uses_saved_tokens_and_original_vmaf_reference(self):
        work = self.failed_run()
        manifest_before = (work / retained.MANIFEST_NAME).read_bytes()
        chunks_before = {item: (hashlib.sha256(item.read_bytes()).hexdigest(), item.stat().st_mtime_ns)
                         for item in (work / "av1an" / "encode").iterdir() if item.is_file()}
        encoder = shutil.which("SvtAv1EncApp")
        shim_dir = self.root / "shim"
        shim_dir.mkdir()
        marker = self.root / "unexpected-encoder-call"
        shim = shim_dir / "SvtAv1EncApp"
        # Capability/version queries delegate; actual encoder execution is recorded and fails.
        shim.write_text("#!" + sys.executable + "\nimport os, sys\nfrom pathlib import Path\n"
                        + "if sys.argv[1:] in (['--help'], ['--version']):\n    os.execv(" + repr(encoder) + ", [" + repr(encoder) + ", *sys.argv[1:]])\n"
                        + "Path(" + repr(str(marker)) + ").write_text(repr(sys.argv[1:]))\nraise SystemExit(99)\n")
        shim.chmod(0o755)
        with patch.dict(os.environ, {"PATH": str(shim_dir) + os.pathsep + os.environ["PATH"]}), \
             patch.object(workflows, "grain_preflight", side_effect=AssertionError("resume grain preflight encoded")):
            self.assertEqual(self.quiet_main(["resume", str(work), "--concat", "ffmpeg", "--vmaf", "--vmaf-threads", "2"]), 0)
        self.assertFalse(marker.exists(), marker.read_text() if marker.exists() else "")
        self.assertEqual((work / retained.MANIFEST_NAME).read_bytes(), manifest_before)
        self.assertEqual(chunks_before, {item: (hashlib.sha256(item.read_bytes()).hexdigest(), item.stat().st_mtime_ns)
                                        for item in (work / "av1an" / "encode").iterdir() if item.is_file()})
        summary = json.loads(self.output.with_name(self.output.stem + ".vmaf.summary.json").read_text())
        self.assertEqual(summary["reference_path"], str(self.source))
        self.assertEqual(summary["statistics"]["frame_count"], 12)
        self.assertEqual(summary["grain"]["requested_level"], 0)

    def test_vmaf_failure_retains_published_media_then_standalone_analysis_succeeds(self):
        config = planning.plan_request(cli.parse_request(self.encode_args("--vmaf", "--vmaf-threads", "2"))).jobs[0]
        with patch.object(workflows, "run_vmaf", side_effect=EncodeError("simulated analysis failure")), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = workflows.execute_job(config)
        self.assertEqual(result.exit_code, 1)
        self.assertTrue(result.media_published)
        self.assertEqual(result.failure_stage, "vmaf")
        before = self.source.read_bytes(), self.output.read_bytes()
        self.command([sys.executable, str(SCRIPTS[0]), "vmaf", str(self.source), str(self.output), "--threads", "2"])
        self.assertEqual(before, (self.source.read_bytes(), self.output.read_bytes()))
        self.command([sys.executable, str(SCRIPTS[0]), "vmaf", str(self.source), str(self.output), "--threads", "2"], expected=1)
        self.assertEqual(before, (self.source.read_bytes(), self.output.read_bytes()))

    def test_legacy_recovery_still_works_without_manifest_and_changed_source_is_protected(self):
        work = self.failed_run()
        protected = self.root / "protected.mkv"
        protected.write_bytes(b"previous output")
        before = protected.read_bytes()
        old_mtime = self.source.stat().st_mtime_ns
        os.utime(self.source, ns=(self.source.stat().st_atime_ns, old_mtime + 1_000_000))
        self.assertEqual(self.quiet_main(["recover", str(work), "-o", str(protected), "--overwrite"]), 1)
        self.assertEqual(protected.read_bytes(), before)
        (work / retained.MANIFEST_NAME).unlink()
        self.assertEqual(self.quiet_main(["recover", str(work), "-o", str(self.output)]), 1)
        self.assertEqual(self.quiet_main(["-i", str(work / "selected-input.mkv"), "-o", str(self.output),
                                         "--recover-workdir", str(work), "--audio", "opus"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
