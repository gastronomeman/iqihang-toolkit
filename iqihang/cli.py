import argparse
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .client import (
    collect_downloadable,
    finish_progress,
    get_cookie,
    get_course_list,
    get_lesson_tree,
    get_video_url,
    number_lessons,
)
from .config import download_directory, download_limits, load_config
from .download import download_lesson, find_ffmpeg


def choose_lesson(root_nodes):
    """返回选中的课时列表；all 批量选当前目录，b 返回上级，q 退出。"""
    trail = []
    current = root_nodes
    while True:
        print()
        for index, lesson in enumerate(current):
            if not lesson["children"] and not lesson["vid"]:
                print(f"Index: {index}, Name: {lesson['name']}, 暂不支持处理直播回放")
            else:
                tag = " [目录]" if lesson["children"] else ""
                seq = f"[{lesson['_seq']:03d}] " if lesson.get("_seq") else ""
                print(f"Index: {index}, {seq}Name: {lesson['name']}{tag}")
        raw = input("选择课程（数字 / all 批量下载当前目录 / b 返回上级 / q 退出）：").strip().lower()
        if raw == "q":
            return []
        if raw == "b":
            if trail:
                current, _ = trail.pop()
            else:
                print("已经是最顶层")
            continue
        if raw == "all":
            lessons = collect_downloadable(current)
            if not lessons:
                print("当前目录下没有可下载课时")
                continue
            print(f"已选择 {len(lessons)} 节可下载课时")
            return lessons
        try:
            lesson = current[int(raw)]
        except (ValueError, IndexError):
            print("输入无效，请重新输入")
            continue
        if lesson["children"]:
            trail.append((current, raw))
            current = lesson["children"]
            continue
        if not lesson["vid"]:
            print("暂不支持处理直播回放")
            continue
        return [lesson]


def main():
    parser = argparse.ArgumentParser(description="爱启航已购课程下载/播放辅助")
    parser.add_argument("-d", "--download", action="store_true", help="只下载 MP4，跳过操作菜单")
    parser.add_argument("-t", "--threads", type=int, default=0, help="每节课分块线程数，默认读 config.json（8）")
    parser.add_argument("-c", "--concurrent", type=int, default=0, help="批量下载时同时下载几节，默认读 config.json（2）")
    args = parser.parse_args()

    config = load_config(Path("config.json"), required=True)

    ffmpeg = find_ffmpeg(config)
    if not ffmpeg:
        print("找不到 ffmpeg，请在 config.json 填写 ffmpeg_path 或安装 Gyan.FFmpeg")
        sys.exit(1)
    print(f"ffmpeg：{ffmpeg}")
    threads, concurrent = download_limits(config, args.threads, args.concurrent)
    print(f"分块线程：{threads}/节，批量并发：{concurrent} 节")

    cookie = get_cookie(config["phone"], config["password"])
    course_list = get_course_list(cookie)
    for index, course in enumerate(course_list):
        print(
            f"Index: {index}, Name: {course['name']}, 上次学到：{course['progress_name'] or '无'}"
        )
    raw = input("选择课程（输入 q 退出）：").strip().lower()
    if raw == "q":
        return
    try:
        course = course_list[int(raw)]
    except (ValueError, IndexError):
        print("输入无效")
        sys.exit(1)

    lesson_tree = get_lesson_tree(course["catalog"], cookie)
    number_lessons(lesson_tree)
    lessons = choose_lesson(lesson_tree)
    if not lessons:
        return

    out_dir = download_directory(config)
    out_dir.mkdir(parents=True, exist_ok=True)

    batch = len(lessons) > 1
    if batch:
        tasks = []
        for lesson in lessons:
            video_url = get_video_url(lesson["vid"], cookie)
            if not video_url:
                print(f"获取视频源出错：{lesson['name']}")
                continue
            tasks.append((lesson, video_url))
        eff_threads = threads if concurrent == 1 else max(2, min(threads, max(2, 16 // concurrent)))
        print(f"批量并发下载：{len(tasks)} 节，同时 {concurrent} 节 × 每节 {eff_threads} 线程")
        with ThreadPoolExecutor(max_workers=concurrent) as pool:
            futures = [
                pool.submit(download_lesson, lesson, url, ffmpeg, out_dir, cookie, eff_threads)
                for lesson, url in tasks
            ]
            for future in as_completed(futures):
                try:
                    future.result()
                except (RuntimeError, OSError, ValueError) as exc:
                    print(f"下载异常：{exc}")
        return

    for lesson in lessons:
        video_url = get_video_url(lesson["vid"], cookie)
        if not video_url:
            print(f"获取视频源出错：{lesson['name']}")
            continue
        if args.download:
            download_lesson(lesson, video_url, ffmpeg, out_dir, cookie, threads)
            continue
        print()
        print("Index: 0, 使用mpv播放课程")
        print("Index: 1, 下载课程")
        print("Index: 2, 标记课程为已学习")
        option = input("选择要进行的操作：").strip()
        if option == "0":
            mpv_path = str(config.get("mpv_path") or "")
            if not mpv_path or not (Path(mpv_path).is_file() or shutil.which(mpv_path)):
                print("未找到 mpv，请先在 config.json 配置 mpv_path")
                continue
            subprocess.run(
                [mpv_path, video_url, f"--force-media-title={lesson['name']}"],
                check=False,
            )
        elif option == "1":
            download_lesson(lesson, video_url, ffmpeg, out_dir, cookie, threads)
        elif option == "2":
            finish_progress(course, lesson, cookie)
            print("标记完成")


def run():
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\n已取消")
    except (RuntimeError, KeyError, OSError, ValueError) as exc:
        print(f"出错了：{exc}")
        sys.exit(1)
