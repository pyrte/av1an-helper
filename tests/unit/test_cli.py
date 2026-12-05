"""Cli unit contracts."""
from __future__ import annotations
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
from av1an_helper_core import cli, encoders, legacy, planning, retained, storage
from av1an_helper_core.models import EncodeError, RecoverRequest, ResumeRequest, replace_config


class CliUnits(unittest.TestCase):
    def test_temporal_filtering_canonical_and_legacy_equivalence(self):
        options = ["--crf", "20", "--disable-temporal-filtering"]
        new = self.job(*options)
        old = planning.plan_request(cli.parse_request([
            "-i", str(self.source), "-o", str(self.output), *options])).jobs[0]
        self.assertEqual(new, old)
        self.assertTrue(new.disable_temporal_filtering)
        self.assertFalse(self.job("--crf", "20").disable_temporal_filtering)
        with self.assertRaisesRegex(EncodeError, "requires --encoder svt-av1"):
            self.job(*options, "--encoder", "libaom")
        for mode in (["--vmaf-only"], ["--recover-workdir", str(self.root)]):
            with self.subTest(mode=mode), self.assertRaisesRegex(EncodeError, "requires encoding or resume"):
                cli.parse_request(["-i", str(self.source), "-o", str(self.output),
                                   "--disable-temporal-filtering", *mode])

    def test_temporal_filtering_survives_saved_resume(self):
        original, work, _ = self.prepared_state("--disable-temporal-filtering")
        resolved = self.resolve(ResumeRequest(work))
        job = planning.plan_request(resolved).jobs[0]
        self.assertTrue(job.disable_temporal_filtering)
        self.assertEqual(encoders.video_params(job), encoders.video_params(original))
        state = retained.serialize_config(original)
        for invalid in (0, 1, "false", None):
            state["video"]["disable_temporal_filtering"] = invalid
            with self.subTest(invalid=invalid), self.assertRaisesRegex(EncodeError, "expected boolean"):
                retained.deserialize_config(state)
        old_state = retained.serialize_config(self.job("--crf", "20"))
        del old_state["video"]["disable_temporal_filtering"]
        self.assertFalse(retained.deserialize_config(old_state).disable_temporal_filtering)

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
            self.assertEqual("--disable-temporal-filtering" in text, full)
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
