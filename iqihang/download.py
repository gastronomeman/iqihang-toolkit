import glob
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from pathlib import Path
from stat import S_ISREG
from urllib.parse import urljoin, urlparse

import requests

from .client import TIMEOUT, make_session

DL_TIMEOUT = 60
CHUNK_RETRY = 3


def safe_filename(name):
    cleaned = re.sub(r'[\\/:*?"<>|]', "_", str(name)).strip().rstrip(".")
    return cleaned[:120] or "course"


def lesson_filename(lesson):
    seq = lesson.get("_seq")
    prefix = f"{seq:03d}_" if seq else ""
    name = safe_filename(lesson["name"])
    if name.lower().endswith(".mp4"):
        name = name[:-4]
    return f"{prefix}{name}.mp4"


def has_download(path):
    try:
        stat = path.stat()
    except OSError:
        return False
    return S_ISREG(stat.st_mode) and stat.st_size > 0


def find_ffmpeg(config):
    """优先用 config 里的路径；留空或占位符时自动在 PATH 和 winget 安装目录查找。"""
    configured = str(config.get("ffmpeg_path") or "").strip()
    if configured and "your/path" not in configured.lower():
        if Path(configured).is_file() or shutil.which(configured):
            return configured
    found = shutil.which("ffmpeg")
    if found:
        return found
    pattern = str(
        Path.home()
        / "AppData/Local/Microsoft/WinGet/Packages"
        / "Gyan.FFmpeg_*"
        / "ffmpeg-*/bin/ffmpeg.exe"
    )
    matches = sorted(glob.glob(pattern), reverse=True)
    if matches:
        return matches[0]
    return None


def fetch_with_retry(url, cookie=None, headers=None, timeout=DL_TIMEOUT):
    last_err = None
    for attempt in range(CHUNK_RETRY):
        check_canceled()
        try:
            s = make_session(cookie)
            resp = s.get(url, headers=headers, timeout=timeout)
            resp.raise_for_status()
            return resp.content
        except requests.RequestException as exc:
            last_err = exc
    raise RuntimeError(f"分块下载失败（重试 {CHUNK_RETRY} 次）：{last_err}")


_local = threading.local()
_progress_callback = ContextVar("progress_callback", default=None)
_cancel_check = ContextVar("cancel_check", default=None)
_proc_hook = ContextVar("proc_hook", default=None)
_log_callback = ContextVar("log_callback", default=None)


@contextmanager
def download_callbacks(*, progress, canceled, process, log):
    callbacks = (
        (_progress_callback, progress),
        (_cancel_check, canceled),
        (_proc_hook, process),
        (_log_callback, log),
    )
    tokens = [(variable, variable.set(callback)) for variable, callback in callbacks]
    try:
        yield
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)


def log_output(message="", *, end="\n", flush=False):
    log = _log_callback.get()
    if log and message.strip():
        for line in message.splitlines():
            if line.strip():
                log(line)
    print(message, end=end, flush=flush)


def notify_proc(action, proc):
    fn = _proc_hook.get()
    if fn and proc is not None:
        try:
            fn(action, proc)
        except Exception:
            pass


def check_canceled():
    fn = _cancel_check.get()
    if fn and fn():
        raise RuntimeError("下载已取消")


def report_progress(done=0, total=0, speed=0.0, status="", unit="MB", downloaded=0):
    cb = _progress_callback.get()
    if cb:
        try:
            cb({
                "label": getattr(_local, "label", "").strip(),
                "done": done,
                "total": total,
                "speed": speed,
                "status": status,
                "unit": unit,
                "downloaded": downloaded,
            })
        except Exception:
            pass


def emit_status(line, final=False):
    """真终端原地覆盖刷新；PyCharm 等控制台逐行输出，保证一定看得到。"""
    line = getattr(_local, "label", "") + line
    now = time.monotonic()
    use_cr = not _log_callback.get() and sys.stdout.isatty()
    last_line = getattr(_local, "last_line", "")
    last_time = getattr(_local, "last_time", 0.0)
    if not final and now - last_time < 0.8 and last_line == line:
        return
    _local.last_line, _local.last_time = line, now
    if use_cr:
        log_output("\r" + line, end="\n" if final else "", flush=True)
    else:
        log_output(line, flush=True)


def print_progress(done, total, extra="", unit="MB", final=False, speed=0.0, status="", downloaded=None):
    """刷新进度条。"""
    pct = min(100.0, done / total * 100) if total else 0.0
    width = 24
    filled = int(width * pct / 100)
    bar = "#" * filled + "-" * (width - filled)
    if unit == "秒":
        amount = f"{done:.0f}/{total:.0f} 秒"
    else:
        amount = f"{done / 1048576:6.1f}/{total / 1048576:6.1f} MB"
    line = f"  [{bar}] {pct:5.1f}%  {amount}"
    if extra:
        line += f"  {extra}"
    emit_status(line, final=final)
    report_progress(done=done, total=total, speed=speed, status=status, unit=unit,
                    downloaded=done if downloaded is None else downloaded)


def probe_source(video_url, cookie):
    """探测源类型与总大小，返回 (kind, final_url, total, reason)。"""
    try:
        s = make_session(cookie)
        probe = s.get(
            video_url,
            headers={"Range": "bytes=0-1"},
            allow_redirects=True,
            timeout=TIMEOUT,
            stream=True,
        )
        final_url = probe.url or video_url
        ctype = probe.headers.get("Content-Type", "").lower()
        status = probe.status_code
        content_length = probe.headers.get("Content-Length")
        content_range = probe.headers.get("Content-Range")
        accept_ranges = probe.headers.get("Accept-Ranges", "").lower()
        probe.close()
    except requests.RequestException as exc:
        return "unknown", video_url, 0, f"探测请求失败：{exc}"

    if "mpegurl" in ctype or urlparse(final_url).path.lower().endswith(".m3u8"):
        return "m3u8", final_url, 0, "m3u8 播放列表"
    total = 0
    if status == 206 and content_range and "/" in content_range:
        try:
            total = int(content_range.rsplit("/", 1)[-1])
        except ValueError:
            pass
    if not total and content_length and status == 200:
        try:
            total = int(content_length)
        except ValueError:
            pass
    if status == 206 and total > 0:
        return "range", final_url, total, "HTTP 206 Range"
    if "bytes" in accept_ranges and total > 0:
        return "range", final_url, total, "Accept-Ranges: bytes"
    return "unknown", final_url, total, f"不支持 Range（HTTP {status}，Accept-Ranges={accept_ranges or '无'}）"


def m3u8_duration(video_url, cookie):
    """从 HLS 播放列表累加 #EXTINF 得到总时长（秒），供进度条算百分比。"""
    try:
        kind, final, _, _ = probe_source(video_url, cookie)
        if kind != "m3u8":
            return 0.0
        text = fetch_with_retry(final, cookie).decode("utf-8", "replace")
        if "#EXT-X-STREAM-INF" in text:
            lines = [l.strip() for l in text.splitlines() if l.strip()]
            for i in range(len(lines) - 1, -1, -1):
                if not lines[i].startswith("#") and "#EXT-X-STREAM-INF" in lines[max(0, i - 1)]:
                    text = fetch_with_retry(urljoin(final, lines[i]), cookie).decode("utf-8", "replace")
                    break
        return sum(float(x) for x in re.findall(r"#EXTINF:([0-9.]+)", text))
    except Exception:
        return 0.0


def finalize_range(tmp_dir, ranges, total, target):
    """按序合并 Range 分块。"""
    with open(target, "wb") as out:
        for idx in range(len(ranges)):
            with open(tmp_dir / f"part_{idx:03d}", "rb") as part:
                shutil.copyfileobj(part, out)
    if target.stat().st_size != total:
        raise RuntimeError("合并后文件大小不符")


def fast_download(cookie, target, threads, probe, defer_finalize=False):
    """Download HTTP byte ranges, or return a merge job when requested."""
    kind, final_url, total, reason = probe
    label = getattr(_local, "label", "")
    if kind != "range" or total < 2 * 1024 * 1024:
        log_output(f"{label}分块跳过：{reason}")
        return False

    size = (total + threads - 1) // threads
    ranges = [(i * size, min((i + 1) * size - 1, total - 1)) for i in range(threads)]
    ranges = [(a, b) for a, b in ranges if a <= b]
    log_output(f"{label}多连接分块下载：{total / 1048576:.1f} MB，{len(ranges)} 块 × {threads} 线程（{reason}）")

    tmp_dir = target.parent / (target.name + ".parts")
    tmp_dir.mkdir(parents=True, exist_ok=True)
    done_bytes = 0
    handoff = False
    start_time = time.monotonic()
    try:
        def get_part(item):
            idx, (start, end) = item
            data = fetch_with_retry(
                final_url, cookie, headers={"Range": f"bytes={start}-{end}"}
            )
            if len(data) != end - start + 1:
                raise RuntimeError(f"分块 {idx} 长度不符：{len(data)} != {end - start + 1}")
            part_path = tmp_dir / f"part_{idx:03d}"
            part_path.write_bytes(data)
            return len(data)

        with ThreadPoolExecutor(max_workers=threads) as pool:
            futures = [pool.submit(copy_context().run, get_part, item) for item in enumerate(ranges)]
            for future in as_completed(futures):
                check_canceled()
                done_bytes += future.result()
                elapsed = max(0.01, time.monotonic() - start_time)
                speed = done_bytes / elapsed / 1048576
                print_progress(done_bytes, total, f"{speed:.1f} MB/s",
                               speed=speed, status="分块下载")
        log_output()
        report_progress(done=done_bytes, total=total, status="合并分块", downloaded=done_bytes)
        if defer_finalize:
            handoff = True
            return {"type": "range", "tmp_dir": tmp_dir, "ranges": ranges,
                    "total": total, "target": target}
        finalize_range(tmp_dir, ranges, total, target)
        return True
    except (RuntimeError, OSError) as exc:
        log_output(f"\n{label}分块下载未完成（{exc}），改用 ffmpeg 单连接")
        if target.exists():
            target.unlink()
        return False
    finally:
        if not handoff:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def ffmpeg_download(ffmpeg, video_url, target, expected_total=0, expected_duration=0):
    """直接把远程 m3u8/视频流交给 ffmpeg 下载成 MP4，用 -progress 显示真实百分比。"""
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-progress", "pipe:1", "-nostats",
        "-y", "-i", video_url, "-c", "copy", "-f", "mp4", str(target),
    ]
    fd, log_path = tempfile.mkstemp(prefix="iqihang_ffmpeg_", suffix=".log")
    os.close(fd)
    start_time = time.monotonic()
    last_size, last_t, speed = 0, start_time, 0.0
    state = {"out_time": 0.0}
    proc = None
    reader = None

    def read_progress(stream):
        for raw in stream:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith(("out_time_us=", "out_time_ms=")):
                try:
                    state["out_time"] = float(line.split("=", 1)[1]) / 1000000
                except ValueError:
                    pass

    try:
        with open(log_path, "wb") as log:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log)
            notify_proc("add", proc)
            reader = threading.Thread(target=read_progress, args=(proc.stdout,), daemon=True)
            reader.start()
            while proc.poll() is None:
                check_canceled()
                size = target.stat().st_size if target.exists() else 0
                now = time.monotonic()
                dt = now - last_t
                if dt >= 0.5:
                    instant = max(0.0, (size - last_size) / dt / 1048576)
                    speed = instant if speed <= 0 else speed * 0.75 + instant * 0.25
                    last_size, last_t = size, now
                    extra = f"{speed:.1f} MB/s  {size / 1048576:.1f} MB  用时 {now - start_time:.0f}s"
                    total = expected_duration
                    if total > 0 and state["out_time"] > 0:
                        print_progress(min(total, state["out_time"]), total, extra,
                                       unit="秒", speed=speed, status="直连下载", downloaded=size)
                    else:
                        emit_status(f"  已写入 {size / 1048576:.1f} MB  {extra}")
                        report_progress(done=size, total=0, speed=speed,
                                        status="直连下载", downloaded=size)
                time.sleep(0.3)
            proc.wait()
            reader.join(timeout=2)
            if proc.stdout:
                proc.stdout.close()
        size = target.stat().st_size if target.exists() else 0
        total = expected_duration
        if total > 0 and state["out_time"] > 0:
            print_progress(total, total, "完成", unit="秒", final=True,
                           status="直连完成", downloaded=size)
        else:
            emit_status(f"  已写入 {size / 1048576:.1f} MB  完成", final=True)
            report_progress(done=size, total=size, status="直连完成", downloaded=size)
        if proc.returncode == 0 and size > 0:
            return True
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            err = f.read().strip()
        log_output(f"ffmpeg 报错：{err[-400:]}")
        return False
    finally:
        if proc:
            notify_proc("remove", proc)
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if os.path.exists(log_path):
            os.unlink(log_path)


def prepare_lesson(lesson, video_url, cookie, threads, out_dir, defer_finalize=False):
    """下载一节课的分片/分块；返回待合成任务 dict，None 表示已存在而跳过。"""
    label = f"[{lesson['_seq']:03d}] " if lesson.get("_seq") else ""
    _local.label = label
    target = out_dir / lesson_filename(lesson)
    if has_download(target):
        log_output(f"{label}跳过（已存在）：{target.name}")
        report_progress(status="跳过", total=1, done=1)
        return None
    log_output(f"{label}下载：{target.name}")
    report_progress(status="开始", total=0, done=0)
    tmp_target = target.with_name(target.name + ".part")
    try:
        check_canceled()
        probe = probe_source(video_url, cookie)
        kind, _, total, _ = probe
        if kind == "m3u8":
            duration = m3u8_duration(video_url, cookie)
            log_output(f"{label}直连下载 MP4（{duration / 60:.1f} 分钟，ffmpeg 直连解封装，无需本地分片）...")
            return {"type": "direct", "tmp_target": tmp_target, "target": target,
                    "label": label, "video_url": video_url, "expected_total": 0,
                    "expected_duration": duration}
        result = fast_download(
            cookie, tmp_target, threads, probe,
            defer_finalize=defer_finalize,
        )
        expected_total = total if kind == "range" else 0
        if result is True:
            job = {"type": "ready", "tmp_target": tmp_target, "target": target, "label": label}
        elif isinstance(result, dict):
            job = {**result, "tmp_target": tmp_target, "target": target,
                   "label": label, "video_url": video_url, "expected_total": expected_total}
        else:
            log_output(f"{label}回退 ffmpeg 单连接下载...")
            job = {"type": "direct", "tmp_target": tmp_target, "target": target,
                   "label": label, "video_url": video_url, "expected_total": expected_total}
        return job
    except RuntimeError as exc:
        report_progress(
            status="已取消" if "下载已取消" in str(exc) else "失败",
            total=1, done=0,
        )
        if tmp_target.exists():
            tmp_target.unlink()
        raise


def finish_lesson(job, ffmpeg):
    """完成最终合成/合并，成功后原子改名为 MP4，并清理临时文件。"""
    label = job.get("label", "")
    _local.label = label
    target = job["target"]
    tmp_target = job["tmp_target"]
    tmp_dir = job.get("tmp_dir")
    try:
        check_canceled()
        kind = job.get("type")
        if kind == "ready":
            ok = True
        elif kind == "range":
            finalize_range(tmp_dir, job["ranges"], job["total"], tmp_target)
            ok = True
        elif kind == "direct":
            ok = ffmpeg_download(ffmpeg, job["video_url"], tmp_target,
                                 job.get("expected_total", 0), job.get("expected_duration", 0))
        else:
            ok = False
        if ok and tmp_target.exists() and tmp_target.stat().st_size > 0:
            os.replace(tmp_target, target)
            log_output(f"{label}已生成 MP4：{target.name}")
            report_progress(status="完成", total=1, done=1)
            return True
        log_output(f"{label}下载失败：{target.name}")
        report_progress(status="失败", total=1, done=0)
        return False
    except RuntimeError as exc:
        report_progress(
            status="已取消" if "下载已取消" in str(exc) else "失败",
            total=1, done=0,
        )
        raise
    finally:
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        if tmp_target.exists():
            tmp_target.unlink()


def download_lesson(lesson, video_url, ffmpeg, out_dir, cookie, threads):
    """单集完整下载（CLI 模式：下载完立即合成这一集）。"""
    job = prepare_lesson(lesson, video_url, cookie, threads, out_dir, defer_finalize=False)
    if job is None:
        return True
    return finish_lesson(job, ffmpeg)
