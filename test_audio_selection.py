#!/usr/bin/env python3
"""Dynamic audio selection contracts; add --integration for real batch encodes."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from decimal import Decimal
import io
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from av1an_helper_core import audio_selection as selection
from av1an_helper_core import cli, legacy, media, planning, retained, workflows
from av1an_helper_core.models import (AudioOptions, Config, CrfQuality, EncodeError,
                                     PublishOptions, VideoOptions, replace_config)

INTEGRATION = "--integration" in sys.argv
if INTEGRATION:
    sys.argv.remove("--integration")
SCRIPT = Path(__file__).with_name("av1an_helper.py").resolve()


def audio_track(title="Main", language="eng", **fields):
    track = {"index": 1, "codec_type": "audio", "codec_name": "flac", "channels": 1,
             "channel_layout": "mono", "sample_rate": "48000", "tags": {},
             "disposition": {"default": 0, "forced": 0}}
    if title is not None:
        track["tags"]["title"] = title
    if language is not None:
        track["tags"]["language"] = language
    track.update(fields)
    return track


def probe_info(*tracks):
    return {"streams": [{"index": 0, "codec_type": "video", "codec_name": "ffv1",
                         "width": 192, "height": 112}, *deepcopy(tracks)],
            "format": {"duration": "0.5"}}


class SelectionUnits(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "source.mkv"
        self.source.write_bytes(b"source")
        self.config = Config(self.source, self.root / "output.mkv",
                             VideoOptions(rate=CrfQuality(Decimal(28))), AudioOptions(tracks=(0,)),
                             publication=PublishOptions(dry_run=True))

    def reference(self, info, indices=(0,)):
        return selection.capture_reference(replace_config(self.config, audio_tracks=indices), info)

    def batch(self, infos, *, indices="0", extra=()):
        source = self.root / "inputs"
        source.mkdir(exist_ok=True)
        for index in range(len(infos)):
            (source / f"{index:02}.mkv").touch()
        args = ["encode", str(source), "--output-dir", str(self.root / "out"),
                "--crf", "28", "--audio-tracks", indices, "--dry-run", *extra]
        return planning.plan_request(cli.parse_request(args))

    def run_batch(self, plan, infos, *, dependency_failure=None):
        paths = {config.input: info for config, info in zip(plan.jobs, infos)}
        tools = {name: "/" + name for name in ("ffmpeg", "ffprobe", "av1an", "SvtAv1EncApp")}

        def probe(path, _):
            info = paths[path]
            if isinstance(info, BaseException):
                raise info
            return info

        with patch.object(workflows, "probe", side_effect=probe), \
             patch.object(workflows.shutil, "which", return_value="/ffprobe"), \
             patch.object(workflows, "dependencies", side_effect=dependency_failure, return_value=tools) as dependencies, \
             patch.object(workflows, "preview_encode") as preview, \
             patch.object(workflows, "create_workdir", side_effect=AssertionError("dry run wrote files")), \
             redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            status = workflows.run_plan(plan)
        return status, preview, dependencies, stdout.getvalue(), stderr.getvalue()

    def test_reference_copies_selected_metadata_and_requested_order(self):
        info = probe_info(audio_track("First", "eng"), audio_track("Second", "jpn"))
        reference = self.reference(info, (1, 0))
        info["streams"][2]["tags"]["title"] = "Changed"
        self.assertEqual(reference.indices, (1, 0))
        self.assertEqual([(item.title, item.language) for item in reference.selected],
                         [("Second", "jpn"), ("First", "eng")])
        with self.assertRaises(AttributeError):
            reference.source = self.root

    def test_unchanged_structure_ignores_duration_ids_and_other_streams(self):
        original = probe_info(audio_track(), audio_track("Commentary"))
        current = deepcopy(original)
        current["format"]["duration"] = "1000"
        current["streams"][1]["index"] = 9
        current["streams"].insert(1, {"index": 2, "codec_type": "subtitle"})
        result = selection.resolve_selection(current, self.reference(original, (1, 0)))
        self.assertEqual(result.indices, (1, 0))
        self.assertFalse(result.structure_changed)

    def test_each_audio_structure_field_triggers_matching(self):
        original = probe_info(audio_track())
        changes = ({"codec_name": "aac"}, {"channels": 2}, {"channel_layout": "stereo"},
                   {"sample_rate": "44100"}, {"disposition": {"default": 1}},
                   {"disposition": {"forced": 1}}, {"tags": {"title": "Other", "language": "eng"}},
                   {"tags": {"title": "Main", "language": "fra"}})
        for fields in changes:
            with self.subTest(fields=fields):
                current = deepcopy(original)
                current["streams"][1].update(fields)
                self.assertNotEqual(selection.audio_structure(current), selection.audio_structure(original))
        result = selection.resolve_selection(probe_info(audio_track(codec_name="aac")), self.reference(original))
        self.assertTrue(result.structure_changed)
        self.assertEqual(result.indices, (0,))

    def test_titles_and_language_aliases_normalize_structure_and_matches(self):
        original = probe_info(audio_track("  Main\t MIX  ", "FRA"), audio_track("Other", "jpn"))
        same = probe_info(audio_track("main mix", " fre "), audio_track("Other", "jpn"))
        result = selection.resolve_selection(same, self.reference(original))
        self.assertFalse(result.structure_changed)
        moved = probe_info(audio_track("Other", "jpn"), audio_track("MAIN   mix", "fre"))
        result = selection.resolve_selection(moved, self.reference(original))
        self.assertEqual(result.indices, (1,))
        self.assertIn("title match", result.reasons[0])

    def test_handler_name_fallback_and_title_precedence(self):
        track = audio_track("   ", "eng")
        track["tags"]["handler_name"] = "Main Handler"
        reference = self.reference(probe_info(track))
        self.assertEqual(reference.selected[0].title, "Main Handler")
        result = selection.resolve_selection(probe_info(audio_track("Other"), audio_track("main handler")), reference)
        self.assertEqual(result.indices, (1,))
        track["tags"]["title"] = "Actual Title"
        self.assertEqual(selection.AudioTrackIdentity.from_track(track).title, "Actual Title")

    def test_reordered_added_and_removed_tracks_preserve_requested_order(self):
        first, second, third = audio_track("First"), audio_track("Second"), audio_track("Third")
        reference = self.reference(probe_info(first, second, third), (2, 0))
        for current, expected in [(probe_info(third, second, first), (0, 2)),
                                  (probe_info(second, third, audio_track("Extra"), first), (1, 3)),
                                  (probe_info(third, first), (0, 1))]:
            with self.subTest(expected=expected):
                self.assertEqual(selection.resolve_selection(current, reference).indices, expected)

    def test_title_matches_require_known_language(self):
        reference = self.reference(probe_info(audio_track("Main", "eng")))
        result = selection.resolve_selection(probe_info(audio_track("Main", "jpn"), audio_track("MAIN", "eng")), reference)
        self.assertEqual(result.indices, (1,))
        with self.assertRaisesRegex(EncodeError, "no tracks in recorded language 'eng'"):
            selection.resolve_selection(probe_info(audio_track("Main", "jpn")), reference)

    def test_partial_fallback_expands_in_place_and_deduplicates(self):
        reference = self.reference(probe_info(audio_track("Main"), audio_track("Missing"),
                                             audio_track("Japanese", "jpn")), (0, 1, 2))
        result = selection.resolve_selection(probe_info(audio_track("Commentary"), audio_track("Alternate"),
                                                       audio_track("Japanese", "jpn"), audio_track("Main")), reference)
        self.assertEqual(result.indices, (3, 0, 1, 2))
        self.assertIn("title not found; language fallback", result.reasons[1])

    def test_overlapping_fallbacks_and_multiple_languages(self):
        reference = self.reference(probe_info(audio_track("Missing A"), audio_track("Missing B"),
                                             audio_track("Absent", "fra")), (2, 0, 1))
        result = selection.resolve_selection(probe_info(audio_track("English A"), audio_track("French A", "fre"),
                                                       audio_track("English B"), audio_track("French B", "fra")), reference)
        self.assertEqual(result.indices, (1, 3, 0, 2))

    def test_ambiguous_title_keeps_all_language_tracks(self):
        reference = self.reference(probe_info(audio_track("Main")))
        result = selection.resolve_selection(probe_info(audio_track("Main"), audio_track("Main"),
                                                       audio_track("Commentary"), audio_track("Main", "jpn")), reference)
        self.assertEqual(result.indices, (0, 1, 2))
        self.assertIn("ambiguous title", result.reasons[0])

    def test_blank_title_does_not_match_other_blank_titles(self):
        reference = self.reference(probe_info(audio_track(None, "eng")))
        result = selection.resolve_selection(probe_info(audio_track(None), audio_track("Main")), reference)
        self.assertEqual(result.indices, (0, 1))
        self.assertIn("missing title", result.reasons[0])

    def test_unknown_language_allows_unique_title_but_never_language_fallback(self):
        for language in (None, "", "  ", "und", " UND "):
            with self.subTest(language=language):
                reference = self.reference(probe_info(audio_track("Main", language)))
                result = selection.resolve_selection(probe_info(audio_track("Other"), audio_track("Main", "jpn")), reference)
                self.assertEqual(result.indices, (1,))
                for current in (probe_info(audio_track("Other", None)),
                                probe_info(audio_track("Main", None), audio_track("Main", "eng"))):
                    with self.assertRaisesRegex(EncodeError, "no usable recorded language"):
                        selection.resolve_selection(current, reference)

    def test_unresolved_selection_and_no_audio_fail_with_identity(self):
        reference = self.reference(probe_info(audio_track("Main", "fra")))
        for current in (probe_info(), probe_info(audio_track("Other", "eng"))):
            with self.subTest(current=current), self.assertRaisesRegex(EncodeError, "Reference audio 0.*title='Main'.*language='fra'"):
                selection.resolve_selection(current, reference)

    def test_batch_remaps_before_validation_and_does_not_mutate_plan(self):
        infos = [probe_info(audio_track("Other"), audio_track("Main")), probe_info(audio_track("Main"))]
        plan = self.batch(infos, indices="1")
        status, preview, _, stdout, _ = self.run_batch(plan, infos)
        self.assertEqual(status, 0)
        self.assertEqual([call.args[0].prepared.audio_tracks for call in preview.call_args_list], [(1,), (0,)])
        self.assertTrue(all(config.audio_tracks == (1,) for config in plan.jobs))
        self.assertIn("Audio structure: changed", stdout)
        self.assertFalse((self.root / "out").exists())

    def test_first_usable_reference_skips_probe_and_validation_failures(self):
        for failure in (EncodeError("bad probe"), probe_info(),
                        probe_info(audio_track("Unsupported", channels=6, channel_layout="5.1(side)"))):
            with self.subTest(failure=failure):
                infos = [failure, probe_info(audio_track("Main")), probe_info(audio_track("Other"), audio_track("Main"))]
                plan = self.batch(infos, extra=("--audio", "opus"))
                status, preview, _, stdout, stderr = self.run_batch(plan, infos)
                self.assertEqual(status, 1)
                self.assertEqual([call.args[0].prepared.audio_tracks for call in preview.call_args_list], [(0,), (1,)])
                self.assertIn(f"Audio selection reference: {plan.jobs[1].input}", stdout)
                self.assertNotIn(f"Audio selection reference: {plan.jobs[0].input}", stdout)
                self.assertIn("Failed input:", stderr)

    def test_skipped_existing_output_does_not_become_audio_reference(self):
        infos = [EncodeError("skipped source must not be probed"), probe_info(audio_track("Main")),
                 probe_info(audio_track("Other"), audio_track("Main"))]
        plan = self.batch(infos)
        plan.jobs[0].output.parent.mkdir()
        plan.jobs[0].output.write_bytes(b"existing output")
        status, preview, dependencies, stdout, stderr = self.run_batch(plan, infos)
        self.assertEqual(status, 0, stderr)
        self.assertEqual([call.args[0].prepared.audio_tracks for call in preview.call_args_list], [(0,), (1,)])
        self.assertEqual(dependencies.call_count, 2)
        self.assertIn(f"Audio selection reference: {plan.jobs[1].input}", stdout)
        self.assertNotIn(f"Audio selection reference: {plan.jobs[0].input}", stdout)
        self.assertIn("2 planned, 0 failed, 0 not processed, 1 skipped", stdout)

    def test_reference_survives_failure_after_validation_and_fallback(self):
        infos = [probe_info(audio_track("Main")),
                 probe_info(audio_track("Alternate"), audio_track("Commentary")),
                 probe_info(audio_track("Commentary"), audio_track("Main"))]
        plan = self.batch(infos)
        tools = {name: "/" + name for name in ("ffmpeg", "ffprobe", "av1an", "SvtAv1EncApp")}
        status, preview, _, stdout, _ = self.run_batch(plan, infos, dependency_failure=[EncodeError("encoder failed"), tools, tools])
        self.assertEqual(status, 1)
        self.assertEqual([call.args[0].prepared.audio_tracks for call in preview.call_args_list], [(0, 1), (1,)])
        self.assertEqual(stdout.count(f"Audio selection reference: {plan.jobs[0].input}"), 3)

    def test_batch_context_is_not_shared_across_runs(self):
        first = [probe_info(audio_track("Main")), probe_info(audio_track("Other"), audio_track("Main"))]
        plan = self.batch(first)
        self.assertEqual(self.run_batch(plan, first)[0], 0)
        second = [probe_info(audio_track("New", "jpn")), probe_info(audio_track("Main"), audio_track("New", "jpn"))]
        status, preview, _, _, _ = self.run_batch(plan, second)
        self.assertEqual(status, 0)
        self.assertEqual(preview.call_args_list[1].args[0].prepared.audio_tracks, (1,))

    def test_selection_failures_follow_batch_continue_and_fail_fast(self):
        infos = [probe_info(audio_track()), probe_info(audio_track("Japanese", "jpn")), probe_info(audio_track())]
        for extra, expected in (((), 2), (("--fail-fast",), 1)):
            with self.subTest(extra=extra):
                status, preview, dependencies, stdout, stderr = self.run_batch(self.batch(infos, extra=extra), infos)
                self.assertEqual(status, 1)
                self.assertEqual(preview.call_count, expected)
                self.assertEqual(dependencies.call_count, expected)
                self.assertIn("cannot resolve", stderr)
                self.assertIn("1 failed", stdout)

    def test_language_fallback_tracks_undergo_opus_layout_validation(self):
        infos = [probe_info(audio_track("Main")),
                 probe_info(audio_track("Alternate"), audio_track("Surround", channels=6, channel_layout="5.1(side)"))]
        status, preview, dependencies, stdout, stderr = self.run_batch(
            self.batch(infos, extra=("--audio", "opus")), infos)
        self.assertEqual(status, 1)
        self.assertEqual(preview.call_count, 1)
        self.assertEqual(dependencies.call_count, 1)
        self.assertIn("language fallback 'eng' -> audio 0,1", stdout)
        self.assertIn("5.1(side)", stderr)

    def test_dynamic_selection_shares_grain_cache_and_context_within_batch(self):
        plan = self.batch([probe_info(audio_track())] * 2, extra=("--film-grain", "8"))
        with patch.object(workflows, "encode_file", return_value=0) as encode, redirect_stdout(io.StringIO()):
            self.assertEqual(workflows.run_plan(plan), 0)
        first, second = encode.call_args_list
        self.assertIs(first.args[1], second.args[1])
        self.assertIs(first.kwargs["audio_selection"], second.kwargs["audio_selection"])

    def test_fail_fast_before_reference_and_interrupt_stop_batch(self):
        for failure, extra, expected in ((EncodeError("bad probe"), ("--fail-fast",), 1),
                                         (KeyboardInterrupt(), (), 130)):
            infos = [failure, probe_info(audio_track())]
            status, preview, dependencies, stdout, _ = self.run_batch(self.batch(infos, extra=extra), infos)
            self.assertEqual(status, expected)
            self.assertEqual(preview.call_count, 0)
            self.assertEqual(dependencies.call_count, 0)
            self.assertIn("1 not processed", stdout)

    def test_all_none_and_single_file_do_not_receive_context(self):
        infos = [probe_info(audio_track())]
        for indices in ("all", "none"):
            with patch.object(workflows, "encode_file", return_value=0) as encode, redirect_stdout(io.StringIO()):
                workflows.run_plan(self.batch(infos, indices=indices))
            self.assertNotIn("audio_selection", encode.call_args.kwargs)
        plan = planning.plan_request(cli.parse_request(["encode", str(self.source), "-o", str(self.config.output),
                                                        "--crf", "28", "--audio-tracks", "0", "--dry-run"]))
        with patch.object(workflows, "encode_file", return_value=0) as encode:
            workflows.run_plan(plan)
        self.assertNotIn("audio_selection", encode.call_args.kwargs)

    def test_resolved_selection_is_saved_before_preparation(self):
        original = probe_info(audio_track("Other"), audio_track("Main"))
        current = probe_info(audio_track("Main"))
        context = selection.AudioSelectionContext(self.reference(original, (1,)))
        config = replace_config(self.config, audio_tracks=(1,), dry_run=False)
        work = self.root / "work"
        work.mkdir()
        with patch.object(workflows, "probe", return_value=current), \
             patch.object(workflows.shutil, "which", return_value="/ffprobe"), \
             patch.object(workflows, "dependencies", return_value={}), \
             patch.object(workflows, "create_workdir", return_value=work), \
             patch.object(workflows, "assemble_fresh", side_effect=EncodeError("stop after manifest")), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = workflows.execute_job(config, audio_selection=context)
        self.assertEqual(result.exit_code, 1)
        state = retained.read_state(work)
        self.assertEqual(state["original"]["audio"]["tracks"], [0])
        self.assertEqual(state["audio_mapping"], [0])

    def test_both_help_variants_explain_matching_and_language_fallback(self):
        for parse, args in ((cli.parse_request, ["encode", "--help"]),
                            (legacy.make_parser().parse_args, ["--help"])):
            with redirect_stdout(io.StringIO()) as stdout, self.assertRaises(SystemExit):
                parse(args)
            text = " ".join(stdout.getvalue().split())
            self.assertIn("batches match titles/languages", text)
            self.assertIn("all tracks in each missing track's language", text)


@unittest.skipUnless(INTEGRATION, "add --integration for real dynamic-selection batches")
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
