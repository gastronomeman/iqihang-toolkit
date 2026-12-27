import os
import subprocess
import sys


FOLDER_DIALOG_SCRIPT = """
import os
import sys
import tkinter as tk
from tkinter import filedialog

root = tk.Tk()
root.withdraw()
root.attributes("-topmost", True)
try:
    initial_dir = os.path.abspath(os.path.expanduser(sys.argv[1]))
    if not os.path.isdir(initial_dir):
        initial_dir = os.path.expanduser("~")
    selected = filedialog.askdirectory(
        parent=root, title="选择下载目录", initialdir=initial_dir, mustexist=True
    )
    if selected:
        print(os.path.normpath(selected))
finally:
    root.destroy()
"""


def pick_directory(initial_dir):
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", FOLDER_DIALOG_SCRIPT, initial_dir],
        capture_output=True,
        encoding="utf-8",
    )
    if result.returncode:
        raise RuntimeError("无法打开系统文件夹选择窗口，请在桌面会话中运行控制台并确认 Python 支持 Tk")
    return result.stdout.rstrip("\r\n") or None


def suspend_process(pid, suspend=True):
    """Windows 下挂起/恢复整个进程（NtSuspendProcess / NtResumeProcess）。"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k32.OpenProcess(0x0800, False, int(pid))  # PROCESS_SUSPEND_RESUME
        if not handle:
            return False
        try:
            nt = ctypes.windll.ntdll
            fn = nt.NtSuspendProcess if suspend else nt.NtResumeProcess
            fn.argtypes = [wintypes.HANDLE]
            return fn(handle) == 0
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return False
