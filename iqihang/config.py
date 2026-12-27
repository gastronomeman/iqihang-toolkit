import json
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"


def load_config(path, *, required=False):
    try:
        with path.open(encoding="utf-8-sig") as f:
            cfg = json.load(f)
    except FileNotFoundError:
        if required:
            raise
        return {}
    if not isinstance(cfg, dict):
        raise ValueError("config.json 必须包含一个 JSON 对象")
    return cfg


def save_config(path, cfg):
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, suffix=".json", delete=False
        ) as f:
            temp_path = Path(f.name)
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.write("\n")
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def download_limits(cfg, threads=None, concurrent=None):
    threads = int(threads or cfg.get("download_threads") or 8)
    concurrent = int(concurrent or cfg.get("concurrent_lessons") or 2)
    return max(1, min(threads, 32)), max(1, min(concurrent, 8))


def download_directory(cfg):
    return Path(cfg.get("download_dir") or ".").expanduser()
