"""The unified runner must report incomplete integration coverage as failure."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import test as runner


class RunnerTests(unittest.TestCase):
    def run_fixture(self, cases, *options, environment_errors=()):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(runner.unittest.TestLoader, "discover", return_value=unittest.TestSuite(cases)), \
                 patch.object(runner, "integration_environment", return_value=({"ffmpeg": "fixture"}, list(environment_errors))), \
                 patch.object(runner, "command_output", return_value=(0, "fixture-commit")), \
                 redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                status = runner.main([*options, "--output-dir", directory])
            report = json.loads(next(Path(directory).glob("*.json")).read_text())
            return status, report

    def test_success_reports_executed_cases_and_source(self):
        status, report = self.run_fixture([unittest.FunctionTestCase(lambda: None)])
        self.assertEqual(status, 0)
        self.assertEqual((report["selected"], report["tests_run"]), (1, 1))
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["commit"], "fixture-commit")

    def test_missing_dependencies_fail_without_executing_integrations(self):
        status, report = self.run_fixture([unittest.FunctionTestCase(lambda: self.fail("executed without tools"))],
                                          "--integration", environment_errors=["Missing executable: av1an"])
        self.assertEqual(status, 1)
        self.assertEqual(report["tests_run"], 0)
        self.assertEqual(report["environment_errors"], ["Missing executable: av1an"])

    def test_skipped_integration_is_incomplete_coverage(self):
        def skipped():
            raise unittest.SkipTest("Missing capability")
        status, report = self.run_fixture([unittest.FunctionTestCase(skipped)], "--integration")
        self.assertEqual(status, 1)
        self.assertEqual(report["tests_run"], 1)
        self.assertEqual(report["skipped"][0]["reason"], "Missing capability")

    def test_empty_selection_cannot_pass(self):
        status, report = self.run_fixture([])
        self.assertEqual(status, 1)
        self.assertEqual(report["status"], "failed")
