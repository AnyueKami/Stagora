"""Shared Windows CLI discovery for Stagora and its standalone runner."""
import os
from pathlib import Path
import shutil
import subprocess


def codex_directory(configured: str = "") -> Path | None:
    raw = str(configured or "").strip()
    if raw and (Path(raw) / "codex.exe").is_file():
        return Path(raw)
    exe = shutil.which("codex.exe")
    if exe and Path(exe).is_file() and Path(exe).parent.name.lower() != "windowsapps":
        return Path(exe).parent
    # The Store changes versioned paths on update. A service launched outside
    # the desktop app may have neither its PATH nor permission to list WindowsApps.
    if os.name == "nt":
        try:
            p = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                 "(Get-AppxPackage -Name OpenAI.Codex).InstallLocation"],
                capture_output=True, text=True, encoding="utf8", errors="replace", timeout=8)
            for line in p.stdout.splitlines():
                root = Path(line.strip())
                candidate = root / "app" / "resources"
                if root.is_absolute() and (candidate / "codex.exe").is_file():
                    return candidate
        except (OSError, subprocess.SubprocessError):
            pass
    readlink = Path("C:/Program Files/Git/usr/bin/readlink.exe")
    aliases = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps"
    if readlink.is_file():
        for link in aliases.glob("OpenAI.Codex_*/*.exe"):
            try:
                p = subprocess.run([str(readlink), str(link)], capture_output=True,
                                   text=True, encoding="utf8", errors="replace", timeout=5)
                for root in Path(p.stdout.strip()).parents:
                    if root.name.lower().startswith("openai.codex_"):
                        candidate = root / "app" / "resources"
                        if (candidate / "codex.exe").is_file():
                            return candidate
            except (OSError, subprocess.SubprocessError):
                continue
    try:
        for cli in Path("C:/Program Files/WindowsApps").glob("OpenAI.Codex_*/app/resources/codex.exe"):
            if cli.is_file():
                return cli.parent
    except OSError:
        pass
    return None

def reasonix_cli(local):
    import re
    files = (local / "Programs/Reasonix/versions").glob("v*/reasonix-cli.exe")
    return max((p for p in files if p.is_file()),
               key=lambda p: tuple(map(int,re.findall(r"\d+",p.parent.name.split("_x64")[0]))),
               default=Path(""))
