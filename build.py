"""使用 PyInstaller 构建 onedir 版本。

用法：在源码目录执行 `python build.py`，产物在 `dist\\录屏工作台`。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

APP_NAME = "录屏工作台"


def main():
    src = os.path.dirname(os.path.abspath(__file__))
    os.chdir(src)
    icon = os.path.join(src, "assets", "icon.ico")
    version_file = os.path.join(src, "version_info.txt")
    args = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--name",
        APP_NAME,
        "--icon",
        icon,
        "--version-file",
        version_file,
        "--add-data",
        "%s;assets" % icon,
        "--collect-all",
        "tkinterdnd2",
        "--collect-all",
        "soundcard",
        "--collect-all",
        "imageio_ffmpeg",
        "--hidden-import",
        "recorder",
        "--hidden-import",
        "tray",
        "--hidden-import",
        "subtitles",
        "main.py",
    ]
    print("运行:", " ".join(args), flush=True)
    result = subprocess.run(args)
    if result.returncode != 0:
        sys.exit(result.returncode)
    dist = os.path.join(src, "dist", APP_NAME)
    for doc_name in ("README.md", "使用说明.txt", "第三方与许可.txt", "LICENSE.txt"):
        doc_src = os.path.join(src, doc_name)
        if os.path.isfile(doc_src):
            shutil.copy2(doc_src, os.path.join(dist, doc_name))
    print("构建完成:", dist, flush=True)
    print("可执行文件:", os.path.join(dist, APP_NAME + ".exe"), flush=True)


if __name__ == "__main__":
    main()
