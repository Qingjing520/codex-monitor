"""Build the private WinForms host from source with the pinned Microsoft SDK."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.0.4402.50"
SHA256 = "ce932a5fc2e49a050839434eec3d31f8ff0b7cb8e2ffcc79cb541b256f4b1f2b"
PACKAGE = f"https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{VERSION}/microsoft.web.webview2.{VERSION}.nupkg"


def compile_memory(target):
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    target.mkdir(exist_ok=True, parents=True)
    subprocess.run([
        str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
        "/codepage:65001", "/out:" + str(target / "CodexMonitor.Memory.exe"),
        "/win32icon:" + str(ROOT / "codex-monitor.ico"), str(ROOT / "windows" / "MemoryOptimizer.cs"),
    ], check=True)


def compile_host(target, sdk=None):
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        if sdk is None:
            sdk = stage / "webview.nupkg"
            curl = Path(os.environ["SystemRoot"]) / "System32/curl.exe"
            subprocess.run([str(curl), "-q", "-fsSL", "--proto", "=https", "--retry", "2",
                            "--max-time", "90", PACKAGE, "-o", str(sdk)], check=True)
        if hashlib.sha256(sdk.read_bytes()).hexdigest() != SHA256:
            raise ValueError("Unexpected WebView2 SDK checksum")
        refs = ["Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll"]
        with zipfile.ZipFile(sdk) as package:
            for name in refs:
                (stage / name).write_bytes(package.read("lib/net462/" + name))
            (stage / "WebView2Loader.dll").write_bytes(package.read("build/native/x64/WebView2Loader.dll"))
            (stage / "WebView2-NOTICES.txt").write_bytes(
                package.read("LICENSE.txt") + b"\n\n" + package.read("NOTICE.txt"))
        subprocess.run([
            str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
            "/codepage:65001", "/out:CodexMonitor.Desktop.exe",
            "/win32icon:" + str(ROOT / "codex-monitor.ico"),
            "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
            *["/r:" + name for name in refs], str(ROOT / "windows" / "Desktop.cs"),
        ], check=True, cwd=stage)
        compile_memory(target)
        for f in stage.iterdir():
            if f.suffix in (".exe", ".dll", ".txt"):
                shutil.copyfile(f, target / f.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / "native")
    args = parser.parse_args()
    compile_host(args.out, args.sdk)
