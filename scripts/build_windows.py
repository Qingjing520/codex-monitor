"""Create the portable Windows x64 executable, optional ZIP and checksums."""

import argparse
import hashlib
import importlib.metadata
import os
import platform
import re
import runpy
from pathlib import Path
import shutil
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = runpy.run_path(str(ROOT / "backend" / "engineering.py"))["VERSION"]
PROGRAM = (
    "monitor.py",
    "desktop.py",
    "memory_tools.py",
    "history.py",
    "usage.py",
    "tray.py",
    "power.py",
    "insights.py",
    "engineering.py",
    "english.py",
)
ASSETS = (
    "index.html",
    "app.js",
    "codex-monitor.png",
    "codex-monitor.ico",
    "tray-attention.ico",
    "tray-running.ico",
    "tray-failed.ico",
)
GUIDE = rf"""Codex Monitor {VERSION} · Windows x64

1. 解压到自己的文件夹，双击 CodexMonitor.exe。无需安装 Python 或使用管理员权限。
2. 默认打开 WebView2 桌面窗口，运行时缺失时回退浏览器。请先在本机使用 Codex 创建会话。
3. 点击「悬浮窗」打开迷你面板，右键可调整透明度、置顶和吸附，双击恢复主窗口。关闭主窗口后托盘继续监控。单击系统托盘的像素猫打开面板，右键可切换通知、发送测试通知或退出。
4. 退出会清除自动关机计划。更新前请确认计划已结束，再停止旧版并替换 EXE。请保留同目录中的可选配置 homes.json、projects.json 和 resume-profiles.json。
5. 自动关机默认关闭。确认后，所有会话停止工作时按所选时长倒计时，默认 60 秒。重试时继续等待，重试耗尽、失败结束或中断也算停止。独立脚本保护及等待用户超时跳过均需手动选择。关闭网页仍有效，可在托盘取消。请先保存其他应用的工作。
6. 在“网络健康”按服务商查看异常。“全文搜索”分批显示结果，只在内存中缓存可见消息。设置、收藏和标签会备份到本机，导出文件请妥善保管。
7. 可选的“系统资源 → 内存优化”默认仅优化 Monitor。智能模式只处理选中的后台应用。深度模式会影响全系统并按需申请管理员权限。
8. 最近 30 天网络事件摘要和最近一次关机请求报告保存在 %LOCALAPPDATA%\.codex-monitor，不含聊天正文。可在退出后清除对应的 health-端口.sqlite 与 last-plan-端口.json。

8. 打开设置可切换语言、恢复设置、检查兼容性、导出诊断或手动检查 GitHub 更新。
Open Settings to switch to English, back up preferences or check for updates. The dashboard reads local Codex records. Shutdown is off by default.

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


def sign_windows(exe, thumbprint, tool=None):
    # SHA-1 identifies the certificate. File and timestamp digests use SHA-256.
    if not re.fullmatch(r"[A-Fa-f0-9]{40}", thumbprint):
        raise ValueError("Expected a 40-digit certificate thumbprint")
    if not tool:
        sdk = Path(os.environ["ProgramFiles(x86)"]) / "Windows Kits/10/bin"
        tools = [
            p
            for p in sdk.glob("10.*/x64/signtool.exe")
            if all(n.isdigit() for n in p.parents[1].name.split("."))
        ]
        if not tools:
            raise FileNotFoundError(
                "Install Windows SDK SignTool or specify --signtool"
            )
        tool = max(tools, key=lambda p: tuple(map(int, p.parents[1].name.split("."))))
    if not tool.is_absolute() or not tool.is_file():
        raise ValueError("SignTool must be an absolute file path")
    subprocess.run(
        [
            str(tool),
            "sign",
            "/s",
            "My",
            "/sha1",
            thumbprint,
            "/fd",
            "SHA256",
            "/tr",
            # Windows SDK SignTool expects the RFC 3161 HTTP endpoint.
            "http://timestamp.digicert.com",
            "/td",
            "SHA256",
            str(exe),
        ],
        check=True,
        timeout=180,
    )
    subprocess.run(
        [str(tool), "verify", "/pa", "/all", "/tw", str(exe)], check=True, timeout=60
    )


def build(output, thumbprint=None, tool=None, sdk=None):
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
            folder = ""
            if name in PROGRAM and name != "monitor.py":
                folder = "backend"
            elif name in ("app.js", "index.html"):
                folder = "ui"
            elif name.startswith("tray-"):
                folder = "icons"
            shutil.copyfile(ROOT / folder / name, stage / name)
        native = stage / "native"
        runpy.run_path(str(ROOT / "scripts" / "build_host.py"))["compile_host"](native, sdk)
        if thumbprint is not None:
            sign_windows(native / "CodexMonitor.Memory.exe", thumbprint, tool)
        licenses = stage / "LICENSES.txt"
        webview_notice = (native / "WebView2-NOTICES.txt").read_text("utf-8-sig")
        licenses.write_text(notices() + "\n\nMicrosoft WebView2 SDK\n" + webview_notice, encoding="utf-8")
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
            str(stage / "out"),
            "--log-level",
            "WARN",
        ]
        args += ["--add-data", "native:native"]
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
        exe = stage / "out" / "CodexMonitor.exe"
        if thumbprint is not None:
            sign_windows(exe, thumbprint, tool)
        subprocess.run([str(exe), "--check"], cwd=stage, timeout=60, check=True)
        archive = exe.with_name("CodexMonitor-Windows-x64.zip")
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(exe, exe.name)
            z.write(licenses, licenses.name)
            signature = (
                "Windows Authenticode signed"
                if thumbprint
                else "Unsigned build / 未签名版本"
            )
            z.writestr(
                "README.txt", (GUIDE + "\n" + signature + "\n").encode("utf-8-sig")
            )
        for candidate in (archive, exe):
            shutil.copyfile(candidate, output / candidate.name)
        exe, archive = output / exe.name, output / archive.name
    sums = "".join(
        f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n"
        for f in (exe, archive)
    )
    (output / "SHA256SUMS.txt").write_text(sums, encoding="ascii", newline="\n")
    print(sums, end="")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument(
        "--sign-thumbprint", help="Windows CurrentUser/My code signing certificate"
    )
    parser.add_argument(
        "--signtool", type=Path, help="Absolute Windows SDK SignTool path"
    )
    parser.add_argument("--sdk", type=Path, help="Local pinned WebView2 NuGet package")
    options = parser.parse_args()
    if options.signtool and not options.sign_thumbprint:
        parser.error("--signtool requires --sign-thumbprint")
    build(options.out.resolve(), options.sign_thumbprint, options.signtool, options.sdk)
