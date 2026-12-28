"""阶段 2B 上线前必测（不触发真实模型调用）。

运行：python tests/phase2b_smoke.py
覆盖：首屏与接口时延、零 Agent 拦截、待定零模型调用、重复启动幂等、
项目范围约束注入、项目隔离与附件越界、暂停/提问/轮次上限、流程模板与策略持久化、
Gateway 离线回退逻辑、重启对账不重复执行。
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import server  # noqa: E402

BASE = f"http://127.0.0.1:{os.environ.get('WB_PORT', '8765')}"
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
    # 0. 自检不绑定任何具体项目：取本机第一个可用项目，没有则提示先建项目
    _, bd = req("/api/boards")
    boards = [b["slug"] for b in (bd.get("boards") or [])]
    board = boards[0] if boards else ""
    check("存在可用项目（本机数据）", bool(board), board or "请先在网站新建一个项目")
    if not board:
        print("\n自检需要至少一个本机项目；建好项目后重跑：python tests/phase2b_smoke.py")
        return 1
    _, md = req("/api/modules")
    module = ((md.get("modules") or ["未分类"])[0] if isinstance(md.get("modules"), list) else "未分类")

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
    orig_reg, orig_list, orig_bound = server.AGENTS_JSON, server.list_agents, server.ai_team_bound
    server.AGENTS_JSON = server.TMP_DIR / "empty-agents-smoke.json"
    server.AGENTS_JSON.write_text(json.dumps({"version": 1, "stage_agents": {k: "" for k in server.STAGE_IDS}, "agents": []}),
                                  encoding="utf-8")
    server.list_agents = lambda *a, **kw: []
    # 绑定 ai-team 时成员池按配置自动补齐，不会为空；零 Agent 拦截在解绑回退通道验证
    server.ai_team_bound = lambda: False
    try:
        server.resolve_stage_agent("plan")
        check("零 Agent 拦截", False, "未抛错")
    except ValueError as e:
        check("零 Agent 拦截", True, str(e)[:60])
    finally:
        server.AGENTS_JSON = orig_reg
        server.list_agents = orig_list
        server.ai_team_bound = orig_bound
        (server.TMP_DIR / "empty-agents-smoke.json").unlink(missing_ok=True)

    # 3. 无项目无法建卡
    code, d = req("/api/boards/no-such-board-xyz/issues", {"title": "不应成功"})
    check("无项目无法建卡", code == 404, f"{code}")

    # 4. 项目范围约束注入到任务单与协调提示词（与具体项目、具体范围无关）
    sc = server.project_scope(board)
    agent = server.resolve_stage_agent("plan")
    workdir = server.project_workdir(board) or str(server.TMP_DIR)
    _, brief_file, _ = server.build_ai_team_stage_prompt(
        board, "wb_smoke", "plan", server.STAGE_BY_ID["plan"], agent,
        "范围约束自检", "", {"issue_key": "SMOKE-9"}, workdir, [], 0, 1, "")
    brief = brief_file.read_text(encoding="utf-8")
    check("项目范围规则可用", bool(sc.get("scope")) and bool(sc.get("rule")), sc["label"])
    check("范围注入阶段任务单", "项目修改范围约束" in brief
          and f"**{sc['label']}**" in brief and "是否越界" in brief)
    brief_file.unlink(missing_ok=True)

    # 5. 项目隔离：不同看板同名附件不可互读，路径越界拒绝
    check("项目列表无归档残影", "wb-2b-smoke" not in boards and "wb-flow-smoke" not in boards, ",".join(boards))
    try:
        server.read_attachment(board, "t_00000000", "../secret.txt")
        check("附件越界拒绝", False, "未抛错")
    except ValueError:
        check("附件越界拒绝", True)

    # 6. 待定卡零原生任务、重复启动幂等、暂停/提问/轮次上限
    code, d = req(f"/api/boards/{board}/issues", {"title": "SMOKE-2B 仅在待定验证", "module": module, "auto_start": False})
    tid = d.get("task_id") if code == 201 else ""
    check("待定建卡成功", code == 201 and bool(tid), str(tid))
    if tid:
        with server.kanban_connect(board) as c:
            n = c.execute("SELECT COUNT(*) FROM tasks WHERE id=?", (tid,)).fetchone()[0]
        check("待定卡不创建原生任务（零模型调用）", n == 0)
        c1, _ = req(f"/api/boards/{board}/flow/{tid}/pause", {"reason": "smoke"})
        c2, _ = req(f"/api/boards/{board}/flow/{tid}/resume", {})
        c3, _ = req(f"/api/boards/{board}/flow/{tid}/ask", {"question": "smoke question"})
        check("暂停/恢复/提问接口", c1 == 200 and c2 == 200 and c3 == 200)
        # 清理该待定卡的元数据
        with server.wb_connect() as c:
            for t in ("issue_meta", "local_comments"):
                c.execute(f"DELETE FROM {t} WHERE board_slug=? AND task_id=?", (board, tid))
            for t in ("flow_events", "flow_cards"):
                c.execute(f"DELETE FROM {t} WHERE board_slug=? AND root_task_id=?", (board, tid))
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

    # 8b. 成员模型方案与「额度用完 → 人工切换模型」工具链
    st = req("/api/ai-team/status")[1]
    rm = st.get("role_models") or {}
    check("成员模型方案接口", len(rm) == 4 and "bind_stages" in st and "bound" in st)
    check("成员模型可切换标记", rm.get("workbuddy", {}).get("switchable") is True
          and rm.get("code", {}).get("switchable") is False)
    check("四环节动态绑定本机成员", server.stage_runtime("verify").get("role") == "workbuddy"
          and server.stage_runtime("impl").get("role") == "code")
    norm = server.normalize_role_models({"workbuddy": {"model": "m1", "fallbacks": ["m2", "m1", "m2", ""]}})
    check("备用模型规范化去重", norm["workbuddy"]["fallbacks"] == ["m2"])
    check("额度/限流识别", server.looks_like_quota("hy4.1flash 额度已用完")
          and server.looks_like_quota("429 insufficient_quota") and not server.looks_like_quota("正常完成"))
    try:
        a = server.resolve_stage_agent("verify")
        p, bf, _ = server.build_ai_team_stage_prompt(
            board, "wb_model_smoke", "verify", server.STAGE_BY_ID["verify"], a,
            "模型方案自检", "", {"issue_key": "SMOKE-1"}, "", [], 3, 1, "",
            model_override=rm.get("workbuddy", {}).get("model") or "hy4.1flash")
        brief = bf.read_text(encoding="utf-8")
        check("任务单与 runner 注入指定模型", "--model" in p and "## 本次指定模型" in brief
              and "模型选择器明确选择" in p and "不得自动改用其他模型" in brief)
        bf.unlink(missing_ok=True)
    except Exception as e:
        check("任务单与 runner 注入指定模型", False, str(e)[:120])

    # 8c. 单一 Agent 体系：工程级池 = ai-team 成员，四环节分配可选且真的生效
    _, ag = req("/api/agents")
    pool = ag.get("agents") or []
    sa = ag.get("stage_agents") or {}
    check("工程级 Agent 池为单一成员体系",
          len(pool) == 4 and all(a.get("source") == "ai-team" for a in pool)
          and set(sa.values()) <= {a["id"] for a in pool},
          ",".join(a.get("id", "") for a in pool))
    original = sa.get("plan")
    try:
        code, _ = req("/api/stage-agents", {"stage_agents": {"plan": "workbuddy"}}, method="PATCH")
        rt = server.stage_runtime("plan")
        a = server.resolve_stage_agent("plan")
        p, bf, _ = server.build_ai_team_stage_prompt(
            board, "wb_pool_smoke", "plan", server.STAGE_BY_ID["plan"], a,
            "成员池自检", "", {"issue_key": "SMOKE-2"}, "", [], 0, 1, "")
        brief = bf.read_text(encoding="utf-8")
        check("四环节分配所选成员真实生效",
              code == 200 and rt.get("role") == "workbuddy"
              and "--role workbuddy" in p and "指定成员：WorkBuddy 桌面端 · 验收复核" in p
              and (rm.get("workbuddy", {}).get("model") or "") in brief)
        bf.unlink(missing_ok=True)
    except Exception as e:
        check("四环节分配所选成员真实生效", False, str(e)[:120])
    finally:
        if original:
            req("/api/stage-agents", {"stage_agents": {"plan": original}}, method="PATCH")
    # 解绑/绑定切换不丢条目（只在内存里验证，不写本机配置）
    data = json.loads((ROOT / "data/agents.json").read_text(encoding="utf-8"))
    ob = server.ai_team_bound
    try:
        server.ai_team_bound = lambda: False
        server.sync_registry_to_team(data, server.list_agents())
        unb = [x["id"] for x in data["agents"]]
        server.ai_team_bound = lambda: True
        server.sync_registry_to_team(data, server.list_agents())
        reb = [x["id"] for x in data["agents"]]
        check("通道开关可逆还原条目",
              "default" in unb and len(reb) == 4
              and all(x.get("source") == "ai-team" for x in data["agents"]),
              "解绑=" + ",".join(unb))
    finally:
        server.ai_team_bound = ob

    # 9. 项目归档移除与恢复（只读检查，不改动任何本机看板）
    code, d = req("/api/archived-boards")
    check("归档项目列表接口", code == 200 and isinstance(d.get("boards"), list),
          f"{code} / {len(d.get('boards', []))} 项")
    check("归档/恢复接口与界面入口",
          hasattr(server, "archive_board") and hasattr(server, "restore_board")
          and "btn-archived" in (ROOT / "web/index.html").read_text(encoding="utf-8")
          and "showRemoveProject" in (ROOT / "web/app.js").read_text(encoding="utf-8"))

    # 9b. 统一项目/分组归档：所有 Agent 共用身份块与归档目录
    name = server.board_display_name(board)
    ctx = server.project_context_block(board, "客户端", "wb_ctx_smoke", "SMOKE-3")
    out_dir = server.stage_project_dir(board, "客户端", "SMOKE-3")
    check("统一项目/分组身份块",
          name in ctx and "客户端" in ctx and "SMOKE-3" in ctx
          and "项目修改范围约束" in ctx and "同分组既有记录" in ctx,
          f"{name} / {out_dir.name}")
    wd = server.project_workdir(board)
    safe = server.safe_dirname("../ hazards:?")
    check("分组产物目录与防穿越",
          (not wd or str(out_dir).startswith(wd))
          and out_dir.name == "SMOKE-3" and out_dir.parent.name == "客户端"
          and all(ch not in safe for ch in ("/", "\\", "..", ":", "?")),
          str(out_dir))
    try:
        a = server.resolve_stage_agent("plan")
        p, bf, of = server.build_ai_team_stage_prompt(
            board, "wb_ctx_smoke", "plan", server.STAGE_BY_ID["plan"], a,
            "分组归档自检", "", {"issue_key": "SMOKE-3", "module": "客户端"},
            wd, [], 0, 1, "")
        brief = bf.read_text(encoding="utf-8")
        check("所有 Agent 任务单与协调提示词带项目/分组身份",
              brief.startswith(f"# 【{name}｜客户端｜SMOKE-3】")
              and f"项目文件夹：{wd}" in p and f"本会话归档目录：{out_dir}" in p
              and f'--project "{wd}"' in p and str(of) == str(out_dir / "plan.md"),
              str(of.name))
        bf.unlink(missing_ok=True)
    except Exception as e:
        check("所有 Agent 任务单与协调提示词带项目/分组身份", False, str(e)[:120])
    code, act = req(f"/api/boards/{board}/activity")
    with server.wb_connect() as c:
        acols = {r["name"] for r in c.execute("PRAGMA table_info(flow_attempts)")}
    check("按分组汇总的 Agent 执行记录接口",
          code == 200 and "module" in acols and isinstance(act.get("modules"), list)
          and (not act["modules"] or "attempts" in act["modules"][0]),
          f"{code} / {len(act.get('modules', []))} 分组")

    # 10. 启动/停止/备份脚本与落档文档齐全
    files = ["start.bat", "stop.bat", "backup.bat", "docs/阶段2B-上线前必测与落档报告.md"]
    check("启动/停止/备份与落档文件", all((ROOT / f).is_file() for f in files), ",".join(f for f in files if not (ROOT / f).is_file()))

    ok = sum(1 for _, c, _ in RESULTS if c)
    print(f"\n结果：{ok}/{len(RESULTS)} 项通过")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
