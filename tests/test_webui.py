import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from iqihang import client, download
from iqihang.config import load_config
from iqihang.manager import Manager


class WebDownloadTests(unittest.TestCase):
    def setUp(self):
        self.output = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(download, "find_ffmpeg", return_value="ffmpeg"))
        self.manager = Manager(self.output / "config.json")
        self.manager.update_config({
            "phone": "test-user",
            "password": "test-password",
            "download_dir": str(self.output),
        })
        self.enterContext(patch.object(client, "get_cookie", return_value="test-token"))
        self.enterContext(patch.object(
            client, "get_course_list", return_value=[{"id": 7, "catalog": 1, "name": "测试课程"}]
        ))
        self.enterContext(patch.object(client, "get_lesson_tree", side_effect=self.lesson_tree))
        self.manager.load_courses()

    @staticmethod
    def lesson_tree(*args):
        return [
            {"name": f"课时 {seq}", "vid": str(seq), "children": []}
            for seq in range(1, 4)
        ]

    def join_batch(self):
        self.manager.thread.join(timeout=5)
        self.assertFalse(self.manager.thread.is_alive())

    def test_existing_and_failed_sources_are_counted_once(self):
        (self.output / "001_课时 1.mp4").write_bytes(b"existing")
        with patch.object(client, "get_video_url", return_value=None) as get_url:
            self.assertTrue(self.manager.start(0, [1, 2, 3])[0])
            self.join_batch()
        self.assertEqual(get_url.call_count, 2)
        status = self.manager.status()
        self.assertEqual(status["summary"], {
            "total": 3, "done": 0, "skipped": 1, "failed": 2, "canceled": 0,
        })
        self.assertEqual(self.manager.status(since=status["log_total"])["logs"], [])

    def test_pause_during_source_lookup_keeps_batch_available_for_resume(self):
        resolving = threading.Event()
        release = threading.Event()
        preparing = threading.Event()

        def get_url(*args):
            resolving.set()
            if not release.wait(timeout=5):
                raise RuntimeError("lookup timed out")
            return "test-url"

        def prepare(*args, **kwargs):
            preparing.set()
            download.log_output("下载准备完成")
            return {"label": "[001]"}

        def finish(job, ffmpeg):
            self.manager.on_progress({"label": job["label"], "status": "完成"})

        with (
            patch.object(client, "get_video_url", side_effect=get_url),
            patch.object(download, "prepare_lesson", side_effect=prepare),
            patch.object(download, "finish_lesson", side_effect=finish),
        ):
            self.assertTrue(self.manager.start(0, [1], concurrent=1)[0])
            try:
                self.assertTrue(resolving.wait(timeout=5))
                self.assertTrue(self.manager.pause()[0])
                release.set()
                self.assertFalse(preparing.wait(timeout=0.1))
                self.assertEqual(self.manager.status()["state"], "paused")
                self.assertTrue(self.manager.resume()[0])
                self.join_batch()
            finally:
                release.set()
                if self.manager.running:
                    self.manager.cancel()
                    self.join_batch()
        self.assertTrue(preparing.is_set())
        status = self.manager.status()
        self.assertEqual(status["summary"]["done"], 1)
        self.assertIn("下载准备完成", [entry["text"] for entry in status["logs"]])

    def test_cancel_counts_queued_lessons(self):
        resolving = threading.Event()
        release = threading.Event()

        def get_url(*args):
            resolving.set()
            if not release.wait(timeout=5):
                raise RuntimeError("lookup timed out")
            return "test-url"

        with patch.object(client, "get_video_url", side_effect=get_url) as lookup:
            self.assertTrue(self.manager.start(0, [1, 2, 3], concurrent=1)[0])
            try:
                self.assertTrue(resolving.wait(timeout=5))
                self.assertTrue(self.manager.cancel()[0])
            finally:
                release.set()
                self.join_batch()
        self.assertEqual(lookup.call_count, 1)
        self.assertEqual(self.manager.status()["summary"]["canceled"], 3)

    def test_cached_catalog_checks_current_files(self):
        target = self.output / "001_课时 1.mp4"
        target.touch()
        with patch.object(client, "get_course_list") as get_courses:
            result = self.manager.load_courses()
            self.assertTrue(result["cached"])
            self.assertFalse(result["courses"][0]["lessons"][0]["exists"])
            target.write_bytes(b"existing")
            result = self.manager.load_courses()
            self.assertTrue(result["courses"][0]["lessons"][0]["exists"])
            get_courses.assert_not_called()

    def test_catalog_preserves_nested_chapters_and_lesson_numbers(self):
        tree = [{
            "name": "第一章 / 基础",
            "children": [
                {"name": "小节", "children": [{"name": "课时 A", "vid": "a", "children": []}]},
                {"name": "小节", "children": [{"name": "课时 B", "vid": "b", "children": []}]},
            ],
        }]
        with patch.object(client, "get_lesson_tree", return_value=tree):
            course = self.manager.load_courses(force=True)["courses"][0]
        self.assertEqual(course["catalog"], [{
            "name": "第一章 / 基础",
            "children": [
                {"name": "小节", "children": [{"seq": 1}]},
                {"name": "小节", "children": [{"seq": 2}]},
            ],
        }])
        self.assertEqual([lesson["name"] for lesson in course["lessons"]], ["课时 A", "课时 B"])

    def test_web_settings_save_tool_paths_without_exposing_credentials(self):
        config = self.manager.update_config({
            "phone": "", "password": "", "mpv_path": "mpv.exe", "ffmpeg_path": "ffmpeg.exe",
        })
        self.assertNotIn("phone", config)
        self.assertNotIn("password", config)
        self.assertEqual(config["mpv_path"], "mpv.exe")
        self.assertEqual(config["ffmpeg_path"], "ffmpeg.exe")
        self.assertIsNotNone(self.manager.courses)
        self.assertEqual(load_config(self.manager.config_path)["password"], "test-password")

        config = self.manager.update_config({"password": "new-password", "ffmpeg_path": ""})
        self.assertEqual(config["ffmpeg_path"], "")
        self.assertIsNone(self.manager.courses)
        saved = load_config(self.manager.config_path)
        self.assertEqual(saved["phone"], "test-user")
        self.assertEqual(saved["password"], "new-password")
        self.assertEqual(saved["mpv_path"], "mpv.exe")
