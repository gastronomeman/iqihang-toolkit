import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from stat import S_ISREG

from . import client, download
from .config import CONFIG_PATH, download_directory, download_limits, load_config, save_config
from .desktop import suspend_process


OUTCOMES = {"跳过": "skipped", "完成": "done", "失败": "failed", "已取消": "canceled"}


class Manager:
    def __init__(self, config_path=CONFIG_PATH):
        self.lock = threading.Lock()
        self.catalog_lock = threading.Lock()
        self.config_path = config_path
        self.config = load_config(config_path)
        self.running = False
        self.paused = False
        self.cancel_event = threading.Event()
        self.resume_event = threading.Event()
        self.resume_event.set()
        self.active_procs = set()
        self.logs = deque(maxlen=50)
        self.log_seq = 0
        self.run_id = 0
        self.progress = {}
        self.summary = {"total": 0, "done": 0, "skipped": 0, "failed": 0, "canceled": 0}
        self.courses = None
        self.cache_time = 0.0
        self.thread = None

    def on_proc(self, action, proc):
        with self.lock:
            if action == "add":
                self.active_procs.add(proc)
                if self.cancel_event.is_set():
                    self.terminate_process(proc)
                elif self.paused:
                    suspend_process(proc.pid, True)
            else:
                self.active_procs.discard(proc)

    @staticmethod
    def terminate_process(proc):
        try:
            proc.terminate()
        except OSError:
            pass

    def add_log(self, text):
        with self.lock:
            self.log_seq += 1
            self.logs.append({"i": self.log_seq, "t": time.strftime("%H:%M:%S"), "text": text})

    def on_progress(self, info):
        label = info.get("label") or "全局"
        with self.lock:
            previous = self.progress.get(label, {}).get("status")
            if previous in OUTCOMES:
                return
            if info.get("status") == "失败" and self.cancel_event.is_set():
                info = {**info, "status": "已取消"}
            self.progress[label] = {**info, "ts": time.monotonic()}
            outcome = OUTCOMES.get(info.get("status"))
            if outcome:
                self.summary[outcome] += 1

    def update_config(self, data):
        with self.lock:
            cfg = dict(self.config)
            for key in ("download_dir", "ffmpeg_path", "mpv_path", "phone", "password"):
                if key not in data:
                    continue
                value = data[key]
                if not isinstance(value, str) or "\0" in value:
                    raise ValueError(f"{key} 必须为有效文本")
                if key not in ("phone", "password") or value:
                    cfg[key] = value
            for key in ("download_threads", "concurrent_lessons"):
                if key in data and data[key] not in (None, ""):
                    cfg[key] = data[key]
            cfg["download_threads"], cfg["concurrent_lessons"] = download_limits(cfg)
            save_config(self.config_path, cfg)
            if any(cfg.get(key) != self.config.get(key) for key in ("phone", "password")):
                self.courses = None
            self.config = cfg
            return self.public_config()

    def public_config(self):
        cfg = self.config
        return {
            "download_dir": cfg.get("download_dir", ""),
            "download_threads": int(cfg.get("download_threads") or 8),
            "concurrent_lessons": int(cfg.get("concurrent_lessons") or 2),
            "has_credentials": bool(cfg.get("phone") and cfg.get("password")),
            "ffmpeg_path": cfg.get("ffmpeg_path") or "",
            "mpv_path": cfg.get("mpv_path") or "",
            "ffmpeg": download.find_ffmpeg(cfg) or "",
            "running": self.running,
        }

    def out_dir(self, cfg=None):
        if cfg is None:
            cfg = self.config
        return download_directory(cfg)

    def build_catalog(self, nodes, lessons, parents=()):
        catalog = []
        for node in nodes:
            name = node.get("name", "")
            if node.get("children"):
                children = self.build_catalog(node["children"], lessons, parents + (name,))
                if children:
                    catalog.append({"name": name, "children": children})
            elif node.get("vid"):
                seq = node.get("_seq", 0)
                catalog.append({"seq": seq})
                lessons.append({
                    "seq": seq,
                    "name": name,
                    "group": " / ".join(parents),
                    "vid": node["vid"],
                    "filename": download.lesson_filename(node),
                })
        return catalog

    def load_courses(self, force=False):
        with self.catalog_lock:
            with self.lock:
                cfg = self.config
                courses = self.courses
                cached = not force and courses is not None and time.monotonic() - self.cache_time < 600
            if not cached:
                if not cfg.get("phone") or not cfg.get("password"):
                    raise ValueError("请先在下载设置中填写手机号和密码")
                cookie = client.get_cookie(cfg["phone"], cfg["password"])
                courses = []
                for index, course in enumerate(client.get_course_list(cookie)):
                    tree = client.get_lesson_tree(course["catalog"], cookie)
                    client.number_lessons(tree)
                    lessons = []
                    catalog = self.build_catalog(tree, lessons)
                    courses.append({
                        "index": index,
                        "id": course["id"],
                        "name": course["name"],
                        "progress_name": course.get("progress_name") or "",
                        "catalog": catalog,
                        "lessons": lessons,
                    })
                with self.lock:
                    if any(cfg.get(key) != self.config.get(key) for key in ("phone", "password")):
                        raise ValueError("账号配置已变更，请重新加载课程")
                    self.courses = courses
                    self.cache_time = time.monotonic()
            out_dir = self.out_dir()
            return {
                "courses": [
                    {**course, "lessons": [
                        {**lesson, "exists": download.has_download(out_dir / lesson["filename"])}
                        for lesson in course["lessons"]
                    ]}
                    for course in courses
                ],
                "cached": cached,
            }

    def start(self, course_index, seqs, threads=None, concurrent=None, course_id=None):
        with self.lock:
            if self.running:
                return False, "已有下载任务在运行，请先停止"
            if self.courses is None or not (0 <= course_index < len(self.courses)):
                return False, "课程不存在，请先刷新课程目录"
            course = self.courses[course_index]
            if course_id is not None and course_id != course["id"]:
                return False, "课程目录已变更，请先刷新"
            wanted = set(seqs)
            lessons = [lesson for lesson in course["lessons"] if lesson["seq"] in wanted]
            if not lessons:
                return False, "没有选中可下载的课时"
            cfg = dict(self.config)
            threads, concurrent = download_limits(cfg, threads, concurrent)
            cfg["download_threads"] = threads
            cfg["concurrent_lessons"] = concurrent
            save_config(self.config_path, cfg)
            self.config = cfg

            self.cancel_event.clear()
            self.paused = False
            self.resume_event.set()
            self.active_procs.clear()
            self.logs.clear()
            self.run_id += 1
            self.progress = {}
            self.summary = {"total": len(lessons), "done": 0, "skipped": 0, "failed": 0, "canceled": 0}
            self.running = True
            self.thread = threading.Thread(
                target=self._run_download, args=(lessons, cfg, threads, concurrent), daemon=True
            )
            try:
                self.thread.start()
            except RuntimeError:
                self.running = False
                self.summary["total"] = 0
                raise
        return True, f"已启动 {len(lessons)} 节课时下载"

    def _run_lesson(self, lesson, cookie, ffmpeg, out_dir, threads):
        self.resume_event.wait()
        if self.cancel_event.is_set():
            return

        label = f"[{lesson['seq']:03d}]"
        try:
            if download.has_download(out_dir / lesson["filename"]):
                self.add_log(f"{label} 跳过（已存在）：{lesson['filename']}")
                self.on_progress({"label": label, "status": "跳过", "total": 1, "done": 1})
                return

            self.on_progress({"label": label, "status": "获取视频源"})
            url = client.get_video_url(lesson["vid"], cookie)
            if not url:
                raise RuntimeError("未找到视频源")
            self.resume_event.wait()
            with download.download_callbacks(
                progress=self.on_progress,
                canceled=self.cancel_event.is_set,
                process=self.on_proc,
                log=self.add_log,
            ):
                download.check_canceled()
                job = download.prepare_lesson(
                    {"_seq": lesson["seq"], "name": lesson["name"], "vid": lesson["vid"]},
                    url, cookie, threads, out_dir, defer_finalize=True,
                )
                if job is not None:
                    download.finish_lesson(job, ffmpeg)
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.add_log(f"{label} {lesson['name']}：{exc}")
            self.on_progress({"label": label, "status": "失败", "total": 1, "done": 0})

    def _run_download(self, lessons, cfg, threads, concurrent):
        try:
            ffmpeg = download.find_ffmpeg(cfg)
            if not ffmpeg:
                raise RuntimeError("找不到 FFmpeg，请检查下载设置中的 FFmpeg 路径")
            out_dir = self.out_dir(cfg)
            out_dir.mkdir(parents=True, exist_ok=True)
            self.add_log(f"ffmpeg：{ffmpeg}")
            self.add_log(f"同时下载 {concurrent} 节课时，输出到 {out_dir}")
            cookie = client.get_cookie(cfg["phone"], cfg["password"])
            with ThreadPoolExecutor(max_workers=concurrent) as pool:
                futures = [
                    pool.submit(self._run_lesson, lesson, cookie, ffmpeg, out_dir, threads)
                    for lesson in lessons
                ]
                for future in futures:
                    future.result()
        except Exception as exc:
            self.add_log(f"出错了：{exc}")
        finally:
            for lesson in lessons:
                self.on_progress({
                    "label": f"[{lesson['seq']:03d}]", "status": "失败", "total": 1, "done": 0,
                })
            self.add_log("已取消下载" if self.cancel_event.is_set() else "全部任务结束")
            with self.lock:
                self.running = False
                self.paused = False
                self.resume_event.set()
                self.active_procs.clear()

    def pause(self):
        with self.lock:
            if not self.running or self.paused:
                return False, "当前没有正在进行的下载"
            self.paused = True
            self.resume_event.clear()
            procs = list(self.active_procs)
            ok = sum(1 for p in procs if suspend_process(p.pid, True))
        self.add_log(f"已暂停：{ok}/{len(procs)} 个下载进程挂起，进度保留")
        return True, "已暂停，进度保留"

    def resume(self):
        with self.lock:
            if not self.running or not self.paused:
                return False, "当前不是暂停状态"
            procs = list(self.active_procs)
            for p in procs:
                suspend_process(p.pid, False)
            self.paused = False
            self.resume_event.set()
        self.add_log(f"已继续：恢复 {len(procs)} 个下载进程")
        return True, "已继续下载"

    def cancel(self):
        with self.lock:
            if not self.running:
                return False, "当前没有运行中的任务"
            was_paused = self.paused
            procs = list(self.active_procs)
            self.cancel_event.set()
            self.paused = False
            self.resume_event.set()
            for p in procs:
                if was_paused:
                    suspend_process(p.pid, False)
                self.terminate_process(p)
        self.add_log("正在取消下载并清理临时文件...")
        return True, "正在取消下载"

    def stop(self):
        return self.cancel()

    def status(self, since=0):
        with self.lock:
            active = [
                {k: v for k, v in item.items() if k != "ts"}
                for item in self.progress.values()
                if time.monotonic() - item.get("ts", 0) < 300
            ]
            return {
                "running": self.running,
                "paused": self.paused,
                "state": "paused" if (self.running and self.paused) else ("running" if self.running else "idle"),
                "summary": dict(self.summary),
                "run_id": self.run_id,
                "progress": active,
                "logs": [l for l in self.logs if l["i"] > since],
                "log_total": self.log_seq,
            }

    def files(self):
        out = self.out_dir()
        if not out.exists():
            return []
        result = []
        for p in out.glob("*.mp4"):
            try:
                st = p.stat()
            except OSError:
                continue
            if S_ISREG(st.st_mode):
                result.append((st.st_mtime, p.name, st.st_size))
        return [
            {"name": name, "size": size, "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))}
            for mtime, name, size in sorted(result, reverse=True)
        ]
