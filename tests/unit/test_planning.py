"""Planning unit regressions."""
from __future__ import annotations
from contextlib import redirect_stdout, redirect_stderr
import io
import os
from unittest.mock import patch
from av1an_helper_core import cli as helper_cli
from av1an_helper_core import models as helper_models
from av1an_helper_core import planning as helper_planning
from av1an_helper_core import vmaf as helper_vmaf
from av1an_helper_core import workflows as helper_workflows
from tests.support.helper_unit import HelperUnitCase as _HelperUnitCase


class PlanningTests(_HelperUnitCase):
    def test_input_output_aliases_are_rejected(self):
        output = self.root / "output.mkv"
        os.link(self.source, output)
        with self.assertRaisesRegex(helper_models.EncodeError, "different files"):
            self.config("--crf", "30", "--overwrite")

    def test_specific_file_and_directory_output_naming(self):
        output = self.root / "out"
        for arguments, name in [(("--output-dir", str(output)), "source.av1.mkv"),
                                (("-o", str(output)), "source.av1.mkv"),
                                (("--output-dir", str(output), "--output-format", "webm", "--output-suffix", "_encoded"), "source_encoded.webm"),
                                (("--output-dir", str(output), "--output-suffix", ""), "source.mkv")]:
            with self.subTest(arguments=arguments):
                jobs = self.plan("-i", str(self.source), "--crf", "30", *arguments)
                self.assertEqual(len(jobs), 1)
                self.assertEqual(jobs[0].output, (output / name).resolve())
                self.assertFalse(output.exists())
        output.mkdir()
        self.assertEqual(self.plan("-i", str(self.source), "-o", str(output), "--crf", "30")[0].output.name,
                         "source.av1.mkv")
        self.assertEqual(self.plan("-i", str(self.source), "-o", str(self.root / "renamed.mp4"), "--crf", "30")[0].output.name,
                         "renamed.mp4")

    def test_directory_discovery_filters_files_and_is_deterministic(self):
        source = self.batch_folder()
        (source / "notes.txt").touch()
        (source / ".hidden.mkv").touch()
        (source / "nested").mkdir()
        (source / "nested" / "04.mkv").touch()
        output = self.root / "out"
        jobs = self.plan("--input-dir", str(source), "--output-dir", str(output), "--crf", "30")
        self.assertEqual([job.input.name for job in jobs], ["01.mkv", "02.mp4", "03.MKV"])
        self.assertEqual([job.output.name for job in jobs], ["01.av1.mkv", "02.av1.mkv", "03.av1.mkv"])
        self.assertFalse(output.exists())

    def test_recursive_discovery_preserves_structure_and_excludes_output_and_hidden_trees(self):
        source = self.batch_folder()
        for name in ("Season 1", "Season 2", ".old.encode-cache"):
            (source / name).mkdir()
            (source / name / "Episode 01.mkv").touch()
        output = source / "encoded"
        output.mkdir()
        (output / "already encoded.mkv").touch()
        jobs = self.plan("-i", str(source), "-o", str(output), "--crf", "30", "--recursive")
        self.assertEqual(len(jobs), 5)
        self.assertIn((output / "Season 1" / "Episode 01.av1.mkv").resolve(), [job.output for job in jobs])
        self.assertFalse(any(".old.encode-cache" in str(job.input) or job.input.name == "already encoded.mkv" for job in jobs))
        # An output directory above the input is also valid; it must not cause
        # all input files to be excluded as if they were prior outputs.
        ancestor_jobs = self.plan("-i", str(source / "Season 1"), "--output-dir", str(self.root), "--crf", "30")
        self.assertEqual(len(ancestor_jobs), 1)

    def test_batch_rejects_collisions_and_output_aliases_to_any_source(self):
        source = self.root / "collision-input"
        source.mkdir()
        (source / "episode.mkv").write_bytes(b"source one")
        (source / "episode.mp4").write_bytes(b"source two")
        output = self.root / "out"
        with self.assertRaisesRegex(helper_models.EncodeError, "filename collision"):
            self.plan("-i", str(source), "-o", str(output), "--crf", "30")
        self.assertFalse(output.exists())
        (source / "episode.mp4").rename(source / "other.mp4")
        output.mkdir()
        os.link(source / "other.mp4", output / "episode.av1.mkv")
        with self.assertRaisesRegex(helper_models.EncodeError, "replace an input"):
            self.plan("-i", str(source), "-o", str(output), "--crf", "30", "--overwrite")
        self.assertEqual((source / "other.mp4").read_bytes(), b"source two")

    def test_directory_argument_restrictions_are_actionable(self):
        source = self.batch_folder()
        for arguments, message in [
            (("--input-dir", str(self.source), "--output-dir", str(self.root / "out")), "Input directory"),
            (("-i", str(source), "-o", str(self.root / "out.mkv")), "requires an output directory"),
            (("-i", str(source), "-o", str(source)), "must differ"),
            (("-i", str(source), "--output-dir", str(self.source)), "not a directory"),
            (("-i", str(source), "-o", str(self.root / "out"), "--resume-workdir", str(self.root)), "specific input file"),
            (("-i", str(self.source), "-o", str(self.root / "out.mkv"), "--recursive"), "require an input directory"),
            (("-i", str(self.source), "-o", str(self.root / "out.mkv"), "--output-suffix", "_av1"), "requires an output directory"),
            (("-i", str(self.source), "--output-dir", str(self.root / "out"), "--output-suffix", "../bad"), "without path separators"),
            (("-i", str(self.source), "-o", str(self.root / "out.mp4"), "--output-format", "mkv"), "must match"),
        ]:
            with self.subTest(arguments=arguments), self.assertRaisesRegex(helper_models.EncodeError, message):
                self.plan(*arguments, "--crf", "30")

    def test_batch_validates_all_destination_paths_before_encoding(self):
        source = self.batch_folder()
        output = self.root / "out"
        output.mkdir()
        (output / "02.av1.mkv").write_bytes(b"existing output")
        (output / "03.av1.mkv").mkdir()
        arguments = ["-i", str(source), "-o", str(output), "--crf", "30"]
        with patch.object(helper_workflows, "encode_file", side_effect=AssertionError("Encoding started before all paths were checked")), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(helper_cli.main(arguments), 1)
        self.assertFalse((output / "01.av1.mkv").exists())
        self.assertEqual((output / "02.av1.mkv").read_bytes(), b"existing output")

    def test_batch_skips_existing_outputs_with_both_cli_syntaxes(self):
        source = self.batch_folder()
        output = self.root / "out"
        output.mkdir()
        existing = output / "02.av1.mkv"
        existing.write_bytes(b"existing output")
        before = (existing.read_bytes(), existing.stat().st_mtime_ns)
        commands = [["-i", str(source), "-o", str(output), "--crf", "30"],
                    ["encode", str(source), "--output-dir", str(output), "--crf", "30"]]
        for command in commands:
            for options in ([], ["--fail-fast"], ["--dry-run"], ["--overwrite"]):
                with self.subTest(command=command, options=options), \
                     patch.object(helper_workflows, "encode_file", return_value=0) as encode, \
                     redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(helper_cli.main(command + options), 0)
                expected = ["01.mkv", "02.mp4", "03.MKV"] if "--overwrite" in options else ["01.mkv", "03.MKV"]
                self.assertEqual([call.args[0].input.name for call in encode.call_args_list], expected)
                self.assertIn("0 skipped" if "--overwrite" in options else "1 skipped", stdout.getvalue())
                self.assertIn("0 failed, 0 not processed", stdout.getvalue())
                self.assertEqual((existing.read_bytes(), existing.stat().st_mtime_ns), before)

    def test_all_existing_outputs_skip_without_probing_or_dependencies(self):
        source = self.batch_folder()
        output = self.root / "out"
        plan = helper_planning.plan_request(helper_cli.parse_request([
            "encode", str(source), "--output-dir", str(output), "--crf", "30", "--vmaf"]))
        output.mkdir()
        for job in plan.jobs:
            job.output.write_bytes(b"existing output")
            for report in helper_vmaf.vmaf_report_paths(job).values():
                report.write_bytes(b"existing report")
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in output.iterdir()}
        for options in ([], ["--fail-fast"], ["--dry-run"]):
            with self.subTest(options=options), \
                 patch.object(helper_workflows, "encode_file") as encode, \
                 patch.object(helper_workflows, "probe") as probe, \
                 patch.object(helper_workflows, "dependencies") as dependencies, \
                 redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(helper_cli.main([
                    "encode", str(source), "--output-dir", str(output), "--crf", "30", "--vmaf", *options]), 0)
            encode.assert_not_called()
            probe.assert_not_called()
            dependencies.assert_not_called()
            self.assertIn("0 failed, 0 not processed, 3 skipped", stdout.getvalue())
        self.assertEqual({path: (path.read_bytes(), path.stat().st_mtime_ns) for path in output.iterdir()}, before)

    def test_single_file_existing_output_is_a_successful_skip(self):
        output = self.root / "existing.mkv"
        output.write_bytes(b"existing output")
        before = (output.read_bytes(), output.stat().st_mtime_ns)
        for prefix in (["-i", str(self.source)], ["encode", str(self.source)]):
            with self.subTest(prefix=prefix), patch.object(helper_workflows, "encode_file") as encode, \
                 redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(helper_cli.main([*prefix, "-o", str(output), "--crf", "30"]), 0)
            encode.assert_not_called()
            self.assertIn("Skipping", stdout.getvalue())
            self.assertIn("output already exists", stdout.getvalue())
        self.assertEqual((output.read_bytes(), output.stat().st_mtime_ns), before)

    def test_batch_skips_output_created_while_an_earlier_file_encodes(self):
        source = self.batch_folder()
        output = self.root / "out"
        plan = helper_planning.plan_request(helper_cli.parse_request([
            "encode", str(source), "--output-dir", str(output), "--crf", "30"]))
        def encode_file(config):
            if config == plan.jobs[0]:
                output.mkdir()
                plan.jobs[1].output.write_bytes(b"created during batch")
            return 0
        with patch.object(helper_workflows, "encode_file", side_effect=encode_file) as encode, \
             redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(helper_workflows.run_plan(plan), 0)
        self.assertEqual([call.args[0] for call in encode.call_args_list], [plan.jobs[0], plan.jobs[2]])
        self.assertIn("2 succeeded, 0 failed, 0 not processed, 1 skipped", stdout.getvalue())
        self.assertEqual(plan.jobs[1].output.read_bytes(), b"created during batch")

    def test_existing_output_does_not_mask_collisions_or_source_aliases(self):
        source = self.batch_folder()
        (source / "01.mp4").touch()
        output = self.root / "out"
        output.mkdir()
        existing = output / "01.av1.mkv"
        existing.write_bytes(b"existing output")
        arguments = ["encode", str(source), "--output-dir", str(output), "--crf", "30"]
        with self.assertRaisesRegex(helper_models.EncodeError, "filename collision"):
            helper_planning.plan_request(helper_cli.parse_request(arguments))
        (source / "01.mp4").unlink()
        existing.unlink()
        os.link(source / "02.mp4", existing)
        with self.assertRaisesRegex(helper_models.EncodeError, "replace an input"):
            helper_planning.plan_request(helper_cli.parse_request(arguments))

    def test_batch_failure_policy_and_interrupt_stop(self):
        source = self.batch_folder()
        arguments = ["-i", str(source), "-o", str(self.root / "out"), "--crf", "30"]
        for options, statuses, count, expected in [([], [0, 1, 0], 3, 1),
                                                   (["--fail-fast"], [1], 1, 1),
                                                   ([], [130], 1, 130)]:
            with self.subTest(options=options, statuses=statuses), \
                 patch.object(helper_workflows, "encode_file", side_effect=statuses) as encode, \
                 redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()):
                self.assertEqual(helper_cli.main(arguments + options), expected)
                self.assertEqual(encode.call_count, count)
                self.assertIn("Batch summary", stdout.getvalue())
        self.assertFalse((self.root / "out").exists())

    def test_empty_directory_has_recursive_hint_and_blocks_invalid_parent(self):
        source = self.root / "empty"
        source.mkdir()
        (source / "notes.txt").touch()
        with self.assertRaisesRegex(helper_models.EncodeError, "add --recursive"):
            self.plan("-i", str(source), "-o", str(self.root / "out"), "--crf", "30")
        parent_file = self.root / "blocked parent"
        parent_file.touch()
        with self.assertRaisesRegex(helper_models.EncodeError, "parent is not a directory"):
            self.plan("-i", str(self.source), "-o", str(parent_file / "output.mkv"), "--crf", "30")
