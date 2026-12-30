"""Private copy for phase2b's deliberately mutating compatibility suite."""

from pathlib import Path
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile


def run():
    project = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "tests").mkdir()
        (root / "data").mkdir()
        for f in list(project.glob("*.py")) + [project / "tests/phase2b_smoke.py"]:
            shutil.copyfile(f, root / f.relative_to(project))
        shutil.copytree(project / "web", root / "web")
        shutil.copytree(project / "docs", root / "docs")
        for f in project.glob("*.bat"):
            shutil.copyfile(f, root / f.name)
        board = root / "hermes/kanban/boards/demo"
        board.mkdir(parents=True)
        (root / "game").mkdir()
        (board / "board.json").write_text(
            json.dumps({"name": "SMOKE", "default_workdir": str(root / "game")})
        )
        c = sqlite3.connect(board / "kanban.db")
        c.execute("CREATE TABLE tasks(id,status,result,title,body,created_at)")
        c.close()
        env = dict(os.environ, HERMES_HOME=str(root / "hermes"), PYTHONUTF8="1", PYTHONPATH=str(root))
        return subprocess.call(
            [
                sys.executable,
                "-B",
                "-c",
                """
import sys,threading
sys.path.insert(0,"tests")
import phase2b_smoke as smoke, server as s
s.run_hermes=lambda *a,**k:(1,"offline")
s.refresh_scan_async=lambda *a,**k:False
s.list_agents=lambda *a,**k:[dict(name="default",display_name="mock",model="fake")]
s.gateway_status=lambda:{"webapp_ok":False}
s.init_wb_db()
with s.ThreadingHTTPServer(("127.0.0.1",0),s.Handler) as server:
    smoke.BASE="http://127.0.0.1:"+str(server.server_port)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    code=smoke.main()
    server.shutdown()
    sys.exit(code)
""",
            ],
            cwd=root,
            env=env,
        )


if __name__ == "__main__":
    sys.exit(run())
