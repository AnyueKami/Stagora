"""Ask the local Stagora instance to shut down only when idle."""

import json
import os
from pathlib import Path
import urllib.error
import urllib.request

if __name__ == "__main__":
    try:
        pid = int(Path(__file__).with_name("data").joinpath("server.pid").read_text())
        url = "http://127.0.0.1:" + str(int(os.getenv("WB_PORT", "8765"))) + "/api/stop"
        req = urllib.request.Request(
            url, json.dumps({"pid": pid}).encode(), {"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=10) as response:
            if json.load(response).get("ok"):
                print("已请求安全停止 Stagora")
    except urllib.error.HTTPError as e:
        raise SystemExit(json.load(e).get("error", "无法停止"))
    except (OSError, ValueError) as e:
        raise SystemExit("未找到可停止的工作台：" + str(e))
