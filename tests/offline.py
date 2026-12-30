"""One command. Never launches the production entry point in place."""

from pathlib import Path
import os
import sys
import subprocess
import time

root = Path(__file__).resolve().parents[1]
commands = [
    [
        sys.executable,
        "-B",
        "-m",
        "unittest",
        "discover",
        "-s",
        "tests",
        "-p",
        "test_*.py",
        "-v",
    ],
    *[
        [sys.executable, "-B", "tests/" + x + ".py"]
        for x in ("isolated_smoke", "browser_demo", "service_check", "large_repo")
    ],
    ["node", "--check", "web/app.js"],
    ["node", "--check", "web/studio.js"],
    ["git", "diff", "--check"],
]
failed = []
for command in commands:
    start = time.monotonic()
    print(">", *command, flush=True)
    try:
        code = subprocess.call(command, cwd=root, env=dict(os.environ, PYTHONUTF8="1"))
    except OSError as exc:
        print(exc)
        code = 1
    if code:
        failed.append(command)
    print("FAIL" if code else "OK", round(time.monotonic() - start, 1), "s", flush=True)
print("Failed:", failed)
sys.exit(bool(failed))
