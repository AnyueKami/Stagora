"""Open an offline backup in a temporary service, with dispatch disabled."""

import json
from pathlib import Path
import sys
import tempfile
import threading
import urllib.request
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backup
import server as s


def check(snapshot):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        backup.restore(snapshot, root, True)
        d = root / "data"
        with patch.multiple(
            s,
            WB_DB=d / "workbench.db",
            DATA_DIR=d,
            TMP_DIR=d / "tmp",
            LOGS_DIR=root,
            BOARDS_DIR=root / "hermes-boards",
            HERMES_HOME=root,
            AI_TEAM_JSON=d / "ai-team.json",
            AGENTS_JSON=d / "agents.json",
            FLOW_POLICY_JSON=d / "flow-policy.json",
            FLOW_TEMPLATES_JSON=d / "flow-templates.json",
            MODULES_JSON=d / "modules.json",
            gateway_status=lambda: {"webapp_ok": False},
            run_hermes=lambda *a, **kw: (1, "offline"),
            list_agents=lambda *a, **kw: [],
            profiles=lambda: [],
            refresh_scan_async=lambda *a, **kw: False,
        ):
            with s.ops.exclusive(s.WB_DB):
                s.init_wb_db()
                s.init_wb_db()
                with s.wb_connect() as c:
                    assert c.execute("pragma integrity_check").fetchone()[0] == "ok"
                with s.ThreadingHTTPServer(("127.0.0.1", 0), s.Handler) as http:
                    threading.Thread(target=http.serve_forever, daemon=True).start()

                    def get(path):
                        url = f"http://127.0.0.1:{http.server_port}/api/" + path
                        with urllib.request.urlopen(url, timeout=10) as r:
                            return json.load(r)

                    try:
                        assert get("health")["phase"] == 8
                        for board in get("boards")["boards"]:
                            prefix = "boards/" + board["slug"] + "/"
                            cards = get(prefix + "issues")["issues"]
                            count = len(get(prefix + "studio")["stats"]["cards"])
                            rules = len(get(prefix + "checks")["checks"]["rules"])
                            print(board["slug"], len(cards), "visible,", count, "cards,", rules, "checks")
                            for x in cards:
                                if x["id"].startswith("wb_"):
                                    assert get(prefix + "issues/" + x["id"])["issue"]["id"] == x["id"]
                    finally:
                        http.shutdown()


if __name__ == "__main__":
    check(Path(sys.argv[1]))
