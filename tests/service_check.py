"""Start and stop the actual entry points inside a disposable empty installation."""

from pathlib import Path
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as tmp:
    target = Path(tmp)
    for path in root.glob("*.py"):
        shutil.copyfile(path, target / path.name)
    shutil.copytree(root / "web", target / "web")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(
        os.environ,
        WB_PORT=str(port),
        HERMES_HOME=tmp,
        LOCALAPPDATA=tmp,
        PATH=str(target),
        PYTHONUTF8="1",
    )
    cmd = [sys.executable, "-B", "server.py"]
    service = subprocess.Popen(cmd, cwd=tmp, env=env)
    try:
        for attempt in range(30):
            if (target / "data/server.pid").exists():
                break
            time.sleep(0.2)
        assert service.poll() is None
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/health", timeout=10
        ) as r:
            health=json.load(r)
            assert health["phase"] == 8 and health["build"]=="8.0"
        second = subprocess.run(
            cmd, cwd=tmp, env=dict(env, WB_PORT="0"), capture_output=True, timeout=10
        )
        assert second.returncode and "已有调度器" in second.stderr.decode("utf8")
        subprocess.run(
            [sys.executable, "-B", "stop.py"], cwd=tmp, env=env, timeout=10, check=True
        )
        assert service.wait(8) == 0
        assert not (target / "data/server.pid").exists()
        print("Service OK")
    finally:
        if service.poll() is None:
            service.terminate()
            service.wait(10)
