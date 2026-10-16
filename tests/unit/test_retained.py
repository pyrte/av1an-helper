"""Retained unit regressions."""
from __future__ import annotations
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
from unittest.mock import patch
from av1an_helper_core import encoders as helper_encoders
from av1an_helper_core import media as helper_media
from av1an_helper_core import models as helper_models
from av1an_helper_core import retained as helper_retained
from av1an_helper_core import storage as helper_storage
from av1an_helper_core import tools as helper_tools
from tests.support.helper_unit import HelperUnitCase as _HelperUnitCase


class RetainedTests(_HelperUnitCase):
    def test_publish_will_not_clobber_a_file_created_during_encoding(self):
        staged, final = self.root / "staged.mkv", self.root / "final.mkv"
        staged.write_bytes(b"new video")
        final.write_bytes(b"existing video")
        with self.assertRaises(helper_models.EncodeError):
            helper_storage.publish(staged, final, False)
        self.assertEqual(final.read_bytes(), b"existing video")
        self.assertEqual(staged.read_bytes(), b"new video")
        helper_storage.publish(staged, final, True)
        self.assertEqual(final.read_bytes(), b"new video")

    def test_attachment_labels_and_order_do_not_change_content(self):
        source = self.attachment_info()
        output = deepcopy(source)
        output["streams"][0].pop("codec_name")
        output["streams"][0]["tags"]["mimetype"] = "font/ttf"
        output["streams"].reverse()
        helper_media.verify_attachments(source, output)

    def test_attachment_verification_detects_loss_corruption_and_duplicates(self):
        source = self.attachment_info()
        for mutation in [lambda data: data["streams"].pop(),
                         lambda data: data["streams"][0].update(extradata_hash="SHA256:ffff"),
                         lambda data: data["streams"][0]["tags"].update(filename="other.ttf"),
                         lambda data: data["streams"].append(deepcopy(data["streams"][0]))]:
            with self.subTest(mutation=mutation):
                output = deepcopy(source)
                mutation(output)
                with self.assertRaisesRegex(helper_models.EncodeError, "Attachments missing or changed"):
                    helper_media.verify_attachments(source, output)

    def test_attachment_verification_requires_content_hash(self):
        source = self.attachment_info()
        source["streams"][0].pop("extradata_hash")
        with self.assertRaisesRegex(helper_models.EncodeError, "SHA-256 hash"):
            helper_media.verify_attachments(source, source)

    def test_recovery_requires_completed_output_but_no_quality_settings(self):
        retained = self.root / "retained"
        retained.mkdir()
        with self.assertRaisesRegex(helper_models.EncodeError, "Completed encoded file not found"):
            self.config("--recover-workdir", str(retained))
        (retained / "encoded.mkv").touch()
        config = self.config("--recover-workdir", str(retained), "--audio", "opus")
        self.assertEqual(config.recover_workdir, retained.resolve())
        self.assertIsNone(config.crf)
        with patch.object(shutil, "which", side_effect=lambda name: "/tools/" + name if name in ("ffprobe", "ffmpeg") else None):
            self.assertEqual(set(helper_tools.dependencies(config, self.audio_info())), {"ffmpeg", "ffprobe"})

    def test_recovery_cannot_overwrite_retained_files(self):
        retained = self.root / "retained"
        retained.mkdir()
        encoded = retained / "encoded.mkv"
        encoded.touch()
        for destination in (encoded, retained / "selected-input.mkv"):
            with self.subTest(destination=destination), self.assertRaisesRegex(helper_models.EncodeError, "Recovery output"):
                self.config("--recover-workdir", str(retained), "-o", str(destination), "--overwrite")
        alias = self.root / "encoded-alias.mkv"
        os.link(encoded, alias)
        with self.assertRaisesRegex(helper_models.EncodeError, "Recovery output"):
            self.config("--recover-workdir", str(retained), "-o", str(alias), "--overwrite")

    def test_resume_reuses_original_cache_and_sets_native_resume(self):
        config, cache, chunks, done = self.resume_state()
        (cache / "chunks.json").write_text(json.dumps(chunks))
        (cache / "done.json").write_text(json.dumps(done))
        (cache / "encode" / "00000.ivf").write_bytes(b"chunk")
        self.assertEqual(helper_retained.check_resume(config, {"streams": []}, "ffprobe"), 1)
        command = helper_encoders.build_command(config, self.audio_info(), {"av1an": "av1an", "ffmpeg": "ffmpeg"}, self.root / "fresh")
        self.assertIn("--resume", command)
        self.assertEqual(Path(command[command.index("--temp") + 1]), cache.resolve())

    def test_resume_rejects_missing_incomplete_or_incompatible_state(self):
        config, cache, chunks, done = self.resume_state()
        with self.assertRaisesRegex(helper_models.EncodeError, "chunks.json and done.json"):
            helper_retained.check_resume(config, {"streams": []}, "ffprobe")
        mutations = [lambda c, d: d.update(done={}),
                     lambda c, d: c[0].update(video_params=["--changed"]),
                     lambda c, d: c[0].update(temp=None),
                     lambda c, d: c[0].update(temp=str(self.root / "other")),
                     lambda c, d: d.update(frames=3),
                     lambda c, d: d.update(audio_done=False),
                     lambda c, d: d["done"]["00000"].update(size_bytes=1),
                     lambda c, d: c.append(deepcopy(c[0]))]
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                current_chunks, current_done = deepcopy(chunks), deepcopy(done)
                mutate(current_chunks, current_done)
                (cache / "chunks.json").write_text(json.dumps(current_chunks))
                (cache / "done.json").write_text(json.dumps(current_done))
                (cache / "encode" / "00000.ivf").write_bytes(b"chunk")
                with self.assertRaises(helper_models.EncodeError):
                    helper_retained.check_resume(config, {"streams": []}, "ffprobe")
        (cache / "chunks.json").write_text(json.dumps(chunks))
        (cache / "done.json").write_text(json.dumps(done))
        (cache / "encode" / "00000.ivf").unlink()
        with self.assertRaisesRegex(helper_models.EncodeError, "missing or empty"):
            helper_retained.check_resume(config, {"streams": []}, "ffprobe")

    def test_resume_requires_the_retained_selection_without_remapping(self):
        config, cache, _, _ = self.resume_state()
        with self.assertRaisesRegex(helper_models.EncodeError, "omit --audio-tracks"):
            self.config("--crf", "30", "--resume-workdir", str(config.resume_workdir), "--audio-tracks", "0")
        with self.assertRaisesRegex(helper_models.EncodeError, "outside"):
            self.config("--crf", "30", "--resume-workdir", str(config.resume_workdir), "-o", str(cache / "output.mkv"))
        (config.resume_workdir / "selected-input.mkv").touch()
        with self.assertRaisesRegex(helper_models.EncodeError, "already selected input"):
            self.config("--crf", "30", "--resume-workdir", str(config.resume_workdir))
