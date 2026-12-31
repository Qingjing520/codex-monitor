"""Create the portable Windows x64 executable, optional ZIP and checksums."""

import argparse
import hashlib
import importlib.metadata
import os
import platform
from pathlib import Path
import shutil
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
VERSION = "1.4.0"
PROGRAM = ("monitor.py", "history.py", "usage.py", "tray.py", "power.py", "insights.py")
ASSETS = (
    "index.html",
    "app.js",
    "codex-monitor.png",
    "codex-monitor.ico",
    "tray-attention.ico",
    "tray-running.ico",
    "tray-failed.ico",
)
GUIDE = fr"""Codex Monitor {VERSION} · Windows x64

1. 解压到自己的文件夹，双击 CodexMonitor.exe。无需安装 Python 或使用管理员权限。
2. 程序会打开浏览器。首次使用前，请先在这台电脑上使用 Codex 创建会话。
3. 关闭标签页后仍可收到后台通知。单击系统托盘的像素猫打开面板，右键可切换通知、发送测试通知或退出。
4. 退出会清除自动关机计划。更新前请确认计划已结束，再停止旧版并替换 EXE。请保留同目录中的可选配置 homes.json、projects.json 和 resume-profiles.json。
5. 自动关机默认关闭。确认后，所有会话停止工作时按所选时长倒计时，默认 60 秒。重试时继续等待，重试耗尽、失败结束或中断也算停止。独立脚本保护及等待用户超时跳过均需手动选择。关闭网页仍有效，可在托盘取消。请先保存其他应用的工作。
6. 在“网络健康”按服务商查看异常。点击“全文搜索”检索已保存的主会话。会话详情可设置置顶、标签和导出 Markdown。收藏和标签只保存在当前浏览器，导出后请注意隐私。
7. 最近 30 天网络事件摘要和最近一次关机请求报告保存在 %LOCALAPPDATA%\.codex-monitor，不含聊天正文。可在退出后清除对应的 health-端口.sqlite 与 last-plan-端口.json。

监控数据来自本机的 Codex 记录。执行归档、恢复或删除还需要可用的 Codex CLI。
永久删除不可恢复。请在可信的个人账户下使用，勿分享授权链接、真实截图或本地配置。
项目和第三方组件的许可声明见 LICENSES.txt。
"""


def notices():
    python_license = (Path(sys.base_prefix) / "LICENSE.txt").read_text("utf-8")
    if "For Zstandard software" not in python_license:
        raise RuntimeError(
            "Use the official CPython 3.14 Windows distribution with its licenses"
        )
    parts = [
        (ROOT / "LICENSE").read_text("utf-8"),
        f"CPython {platform.python_version()} and bundled libraries\n"
        f"SQLite {sqlite3.sqlite_version} (public domain)\n"
        f"{ssl.OPENSSL_VERSION} (Apache License 2.0)\n"
        "Copyright The OpenSSL Project Authors\n"
        "Zstandard is also used by python-zstandard.\n\n" + python_license,
    ]
    for name in ("psutil", "zstandard", "pyinstaller"):
        package = importlib.metadata.distribution(name)
        license_file = next(
            p
            for p in package.files
            if p.name in ("LICENSE", "LICENSE.txt", "COPYING.txt")
            and ".dist-info/" in str(p)
        )
        parts.append(
            f"{name} {package.version}\n\n" + license_file.read_text(encoding="utf-8")
        )
    return "\n\n".join(parts)


def version_info():
    from PyInstaller.utils.win32 import versioninfo as vi

    numbers = tuple(int(n) for n in VERSION.split(".")) + (0,)
    fields = {
        "FileDescription": "Codex Monitor",
        "FileVersion": VERSION,
        "OriginalFilename": "CodexMonitor.exe",
        "ProductName": "Codex Monitor",
        "ProductVersion": VERSION,
    }
    table = vi.StringTable(
        "040904B0", [vi.StringStruct(k, v) for k, v in fields.items()]
    )
    return str(
        vi.VSVersionInfo(
            ffi=vi.FixedFileInfo(
                filevers=numbers,
                prodvers=numbers,
                mask=63,
                flags=0,
                OS=0x40004,
                fileType=1,
                subtype=0,
                date=(0, 0),
            ),
            kids=[
                vi.StringFileInfo([table]),
                vi.VarFileInfo([vi.VarStruct("Translation", [1033, 1200])]),
            ],
        )
    )


def build(output):
    if (
        sys.platform != "win32"
        or sys.version_info[:2] != (3, 14)
        or platform.machine().upper() != "AMD64"
    ):
        raise SystemExit("Use CPython 3.14 x64 on Windows x64.")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="codex-monitor-build-") as tmp:
        stage = Path(tmp)
        # Never collect a checkout, a home folder, or the user's installation.
        for name in PROGRAM + ASSETS:
            shutil.copyfile(ROOT / name, stage / name)
        licenses = stage / "LICENSES.txt"
        licenses.write_text(notices(), encoding="utf-8")
        (stage / "version.txt").write_text(version_info(), encoding="utf-8")
        args = [
            sys.executable,
            "-I",
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--noupx",
            "--onefile",
            "--windowed",
            "--name",
            "CodexMonitor",
            "--icon",
            "codex-monitor.ico",
            "--version-file",
            "version.txt",
            "--distpath",
            str(output),
            "--log-level",
            "WARN",
        ]
        for name in (*ASSETS, licenses.name):
            args += ["--add-data", name + ":."]
        subprocess.run(
            args + ["monitor.py"],
            cwd=stage,
            check=True,
            # Keep DLLs from other developer tools on PATH out of this package.
            env={
                **os.environ,
                "PATH": os.pathsep.join(
                    (sys.base_prefix, str(Path(os.environ["SystemRoot"]) / "System32"))
                ),
                "PYINSTALLER_CONFIG_DIR": str(stage / "cache"),
            },
        )
        exe = output / "CodexMonitor.exe"
        subprocess.run([str(exe), "--check"], cwd=stage, timeout=60, check=True)
        archive = output / "CodexMonitor-Windows-x64.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(exe, exe.name)
            z.write(licenses, licenses.name)
            z.writestr("README.txt", GUIDE.encode("utf-8-sig"))
    sums = "".join(
        f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n"
        for f in (exe, archive)
    )
    (output / "SHA256SUMS.txt").write_text(sums, encoding="ascii", newline="\n")
    print(sums, end="")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    build(parser.parse_args().out.resolve())
