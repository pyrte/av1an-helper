"""Shared helper unit fixtures; contains no collected tests."""
from __future__ import annotations
import unittest
from pathlib import Path
import tempfile
from unittest.mock import patch
from av1an_helper_core import encoders as helper_encoders
from av1an_helper_core import legacy as helper_legacy


class HelperUnitCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.mkv"
        self.source.touch()
        # Probe results are synthetic in units. Do not require a real executable
        # merely to reach those mocked probes on a clean developer/CI machine.
        executable = patch("av1an_helper_core.workflows.shutil.which",
                           side_effect=lambda name: "/fixture/ffprobe" if name == "ffprobe" else None)
        executable.start()
        self.addCleanup(executable.stop)

    def config(self, *options):
        arguments = ["-i", str(self.source), "-o", str(self.root / "output.mkv")]
        return helper_legacy.get_config(helper_legacy.make_parser().parse_args(arguments + list(options)))

    def audio_info(self, layout="5.1", channels=6):
        return {"streams": [{"codec_type": "video", "codec_name": "ffv1", "width": 320, "height": 192},
                            {"index": 1, "codec_type": "audio", "codec_name": "flac", "channels": channels,
                             "channel_layout": layout, "sample_rate": "48000", "tags": {"language": "fra", "title": "Soundtrack"},
                             "disposition": {"default": 1, "forced": 0}}], "format": {"duration": "2.000"}}

    def attachment_info(self):
        return {"streams": [
            {"codec_type": "attachment", "codec_name": "ttf", "extradata_hash": "SHA256:abcd",
             "tags": {"filename": "font.ttf", "mimetype": "application/x-truetype-font"}},
            {"codec_type": "attachment", "extradata_hash": "SHA256:1234",
             "tags": {"filename": "notes.txt", "mimetype": "text/plain"}},
        ]}

    def resume_state(self):
        retained = self.root / "resume"
        cache = retained / "av1an"
        (cache / "encode").mkdir(parents=True, exist_ok=True)
        config = self.config("--crf", "30", "--resume-workdir", str(retained))
        chunk = {"index": 0, "temp": str(cache.resolve()), "output_ext": "ivf", "passes": 1,
                 "encoder": "svt_av1", "video_params": helper_encoders.video_params(config)}
        done = {"frames": 2, "done": {"00000": {"frames": 2, "size_bytes": 5}}, "audio_done": True}
        return config, cache, [chunk], done

    def plan(self, *arguments):
        return helper_legacy.plan_jobs(helper_legacy.make_parser().parse_args(list(arguments)))

    def batch_folder(self):
        folder = self.root / "inputs"
        folder.mkdir()
        for name in ("01.mkv", "02.mp4", "03.MKV"):
            (folder / name).write_bytes(name.encode())
        return folder
