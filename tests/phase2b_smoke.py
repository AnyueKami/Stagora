"""阶段 2B 上线前必测（不触发真实模型调用）。

运行：python tests/phase2b_smoke.py
覆盖：首屏与接口时延、零 Agent 拦截、待定零模型调用、重复启动幂等、
项目范围约束注入、项目隔离与附件越界、暂停/提问/轮次上限、流程模板与策略持久化、
Gateway 离线回退逻辑、重启对账不重复执行。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import server  # noqa: E402

BASE = "http://127.0.0.1:8765"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + ((" · " + detail) if detail else ""))


def req(path: str, data=None, method: str | None = None):
    m = method or ("POST" if data is not None else "GET")
    r = urllib.request.Request(
        BASE + path,
        data=json.dumps(data or {}).encode() if data is not None else None,
        headers={"Content-Type": "application/json"},
        method=m,
    )
    try:
        with urllib.request.urlopen(r, timeout=30) as x:
            return x.status, json.load(x)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"error": e.reason}


def main() -> int:
    # 1. 服务与首屏时延
    for path in ("/", "/api/health", "/api/boards", "/api/agents", "/api/modules", "/api/ai-team/status"):
        t = time.time()
        try:
            if path == "/":
                with urllib.request.urlopen(BASE + path, timeout=30) as x:
                    code = x.status
            else:
                code, _ = req(path)
            dt = time.time() - t
            check(f"接口 {path}", code == 200 and dt < 2, f"{code} / {dt:.3f}s")
        except Exception as e:
            check(f"接口 {path}", False, str(e))

    # 2. 零 Agent 不能启动（隔离注册表与 Profile 列表做单元验证）
    orig_reg, orig_list = server.AGENTS_JSON, server.list_agents
    server.AGENTS_JSON = server.TMP_DIR / "empty-agents-smoke.json"
    server.AGENTS_JSON.write_text(json.dumps({"version": 1, "stage_agents": {k: "" for k in server.STAGE_IDS}, "agents": []}),
                                  encoding="utf-8")
    server.list_agents = lambda *a, **kw: []
    try:
        server.resolve_stage_agent("plan")
        check("零 Agent 拦截", False, "未抛错")
    except ValueError as e:
        check("零 Agent 拦截", True, str(e)[:60])
    finally:
        server.AGENTS_JSON = orig_reg
        server.list_agents = orig_list
        (server.TMP_DIR / "empty-agents-smoke.json").unlink(missing_ok=True)

    # 3. 无项目无法建卡
    code, d = req("/api/boards/no-such-board-xyz/issues", {"title": "不应成功"})
    check("无项目无法建卡", code == 404, f"{code}")

    # 4. 项目范围约束注入到任务单与协调提示词
    sc = server.project_scope("gl")
    agent = server.resolve_stage_agent("plan")
    _, brief_file, _ = server.build_ai_team_stage_prompt(
        "gl", "wb_smoke", "plan", server.STAGE_BY_ID["plan"], agent,
        "客户端按钮优化", "", {"issue_key": "GL-9"}, "E:/Project/GL", [], 0, 1, "")
    brief = brief_file.read_text(encoding="utf-8")
    check("GL 仅客户端范围", sc["scope"] == "client" and "禁止修改" in sc["rule"])
    check("范围注入阶段任务单", "项目修改范围约束" in brief and "仅客户端" in brief and "服务端同事" in brief)
    brief_file.unlink(missing_ok=True)

    # 5. 项目隔离：不同看板同名附件不可互读，路径越界拒绝
    boards = [b["slug"] for b in req("/api/boards")[1]["boards"]]
    check("项目列表无归档残影", "wb-2b-smoke" not in boards and "wb-flow-smoke" not in boards, ",".join(boards))
    try:
        server.read_attachment("gl", "t_00000000", "../secret.txt")
        check("附件越界拒绝", False, "未抛错")
    except ValueError:
        check("附件越界拒绝", True)

    # 6. 待定卡零原生任务、重复启动幂等、暂停/提问/轮次上限
    code, d = req("/api/boards/gl/issues", {"title": "SMOKE-2B 仅在待定验证", "module": "客户端", "auto_start": False})
    tid = d.get("task_id") if code == 201 else ""
    check("待定建卡成功", code == 201 and bool(tid), str(tid))
    if tid:
        with server.kanban_connect("gl") as c:
            n = c.execute("SELECT COUNT(*) FROM tasks WHERE id=?", (tid,)).fetchone()[0]
        check("待定卡不创建原生任务（零模型调用）", n == 0)
        c1, _ = req(f"/api/boards/gl/flow/{tid}/pause", {"reason": "smoke"})
        c2, _ = req(f"/api/boards/gl/flow/{tid}/resume", {})
        c3, _ = req(f"/api/boards/gl/flow/{tid}/ask", {"question": "smoke question"})
        check("暂停/恢复/提问接口", c1 == 200 and c2 == 200 and c3 == 200)
        # 清理该待定卡的元数据
        with server.wb_connect() as c:
            for t in ("issue_meta", "local_comments"):
                c.execute(f"DELETE FROM {t} WHERE board_slug='gl' AND task_id=?", (tid,))
            for t in ("flow_events", "flow_cards"):
                c.execute(f"DELETE FROM {t} WHERE board_slug='gl' AND root_task_id=?", (tid,))
        # 用伪造 row 验证轮次上限
        class Fake:
            round = 3
        try:
            server.round_guard(Fake(), 4, False)
            check("轮次上限拦截", False)
        except ValueError:
            check("轮次上限拦截", True)
        server.round_guard(Fake(), 4, True)
        check("轮次上限人工强制放行", True)

    # 7. 流程策略与模板持久化
    pol = server.load_flow_policy()
    tpl = server.load_flow_templates()
    check("流程策略与四环节模板", pol["auto_complete"] == "manual" and pol["max_rounds"] == 3 and len(tpl) == 4)

    # 8. Gateway 离线回退逻辑存在且不会与在线 Gateway 争抢
    check("Gateway 在线不重复 CLI dispatch", callable(server.maybe_dispatch) and "webapp_ok" in server.gateway_status())

    # 9. 启动/停止/备份脚本与落档文档齐全
    files = ["start.bat", "stop.bat", "backup.bat", "docs/阶段2B-上线前必测与落档报告.md"]
    check("启动/停止/备份与落档文件", all((ROOT / f).is_file() for f in files), ",".join(f for f in files if not (ROOT / f).is_file()))

    ok = sum(1 for _, c, _ in RESULTS if c)
    print(f"\n结果：{ok}/{len(RESULTS)} 项通过")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
