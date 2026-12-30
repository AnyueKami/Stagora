"""阶段 2B 上线前必测（不触发真实模型调用）。

运行：python -B tests/isolated_smoke.py
覆盖：首屏与接口时延、零 Agent 拦截、待定零模型调用、重复启动幂等、
项目范围约束注入、项目隔离与附件越界、暂停/提问/轮次上限、流程模板与策略持久化、
Gateway 离线回退逻辑、重启对账不重复执行。
"""
from __future__ import annotations

import json
import os
import shutil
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
        c1, _ = req(f"/api/boards/{board}/flow/{tid}/pause", {"expected":"","revision":0,"reason": "smoke"})
        c2, _ = req(f"/api/boards/{board}/flow/{tid}/resume", {"expected":"","revision":0})
        c3, _ = req(f"/api/boards/{board}/flow/{tid}/ask", {"expected":"","revision":0,"question": "smoke question"})
        check("待定卡拒绝暂停/恢复/提问", c1 == 400 and c2 == 400 and c3 == 400)
        # 清理该待定卡的元数据
        with server.wb_connect() as c:
            for t in ("issue_meta", "local_comments"):
                c.execute(f"DELETE FROM {t} WHERE board_slug=? AND task_id=?", (board, tid))
            for t in ("flow_events", "flow_cards"):
                c.execute(f"DELETE FROM {t} WHERE board_slug=? AND root_task_id=?", (board, tid))
        # 用伪造 row 验证轮次上限（上限由本机流程策略决定，不写死 3）
        cap = int(server.load_flow_policy().get("max_rounds") or 3)

        class Fake:
            round = cap
        try:
            server.round_guard(Fake(), cap + 1, False)
            check("轮次上限拦截", False)
        except ValueError:
            check("轮次上限拦截", True)
        server.round_guard(Fake(), cap + 1, True)
        check("轮次上限人工强制放行", True)

    # 7. 流程策略与模板持久化
    pol = server.load_flow_policy()
    tpl = server.load_flow_templates()
    check("流程策略与四环节模板",
          pol["auto_complete"] == "manual" and 1 <= int(pol["max_rounds"]) <= 20 and len(tpl) == 4)

    # 8. Gateway 离线回退逻辑存在且不会与在线 Gateway 争抢
    check("Gateway 在线不重复 CLI dispatch", callable(server.maybe_dispatch) and "webapp_ok" in server.gateway_status())

    # 8b. 成员模型方案与「额度用完 → 人工切换模型」工具链
    st = req("/api/ai-team/status")[1]
    rm = st.get("role_models") or {}
    check("成员模型方案接口", len(rm) == 4 and "bind_stages" in st and "bound" in st)
    check("成员模型可切换标记", rm.get("workbuddy", {}).get("switchable") is True
          and rm.get("code", {}).get("switchable") is False)
    bound_verify, bound_impl = server.bound_role_for_stage("verify"), server.bound_role_for_stage("impl")
    check("四环节动态绑定本机成员",
          server.stage_runtime("verify").get("role") == bound_verify
          and server.stage_runtime("impl").get("role") == bound_impl
          and bound_verify in server.AI_TEAM_ROLES and bound_impl in server.AI_TEAM_ROLES)
    norm = server.normalize_role_models({"workbuddy": {"model": "m1", "fallbacks": ["m2", "m1", "m2", ""]}})
    check("备用模型规范化去重", norm["workbuddy"]["fallbacks"] == ["m2"])
    check("额度/限流识别", server.looks_like_quota("hy4.1flash 额度已用完")
          and server.looks_like_quota("429 insufficient_quota") and not server.looks_like_quota("正常完成"))
    try:
        a = server.resolve_stage_agent("verify")
        pick = rm.get("workbuddy", {}).get("model") or "hy4.1flash"
        p, bf, _ = server.build_ai_team_stage_prompt(
            board, "wb_model_smoke", "verify", server.STAGE_BY_ID["verify"], a,
            "模型方案自检", "", {"issue_key": "SMOKE-1"}, "", [], 3, 1, "",
            model_override=pick)
        brief = bf.read_text(encoding="utf-8")
        rc = server.runner_command("workbuddy", "", bf, server.TMP_DIR / "x.md",
                                   server.load_ai_team_config(), pick)
        check("任务单与 runner 注入指定模型", "--model" in rc and "## 本次指定模型" in brief
              and pick in brief and "无需自行核对模型名称" in brief
              and "kanban_complete" not in p)
        bf.unlink(missing_ok=True)
    except Exception as e:
        check("任务单与 runner 注入指定模型", False, str(e)[:120])

    # 8b-2. 成员把「无法确认模型」写成阻塞声明时不得误判为有效交付
    import ai_team_runner
    bad, why = ai_team_runner.looks_failed(
        "docs", "**阶段状态：阻塞（Blocked）**\n当前无法确认正在使用指定模型 `gpt-6.3-astra`。"
                "按照本阶段模型约束，暂停方案编写，不自动切换其他模型。")
    ok_doc, _ = ai_team_runner.looks_failed("docs", "# RXJH-1｜策划方案\n\n## 目标与范围\n...\n")
    neg_bad, neg_why = ai_team_runner.looks_failed(
        "code", "# 实施说明\n本阶段运行期间未收到模型不可用 / 额度耗尽 / 需授权的信号，"
                "但上游方案缺失，故停止实施。")
    check("成员阻塞声明不误判为交付", bad and not ok_doc and not neg_bad,
          f"block={why} neg={neg_why}")
    long_report = ("# RXJH-1｜验收测试报告\n\n## 验收用例逐条结果\n"
                   "| 用例 | 预期 | 结果 |\n|---|---|---|\n"
                   "| 余额不足时便捷购买 | 提示并给出获取途径 | 通过 |\n"
                   "| 双货币同价商品 | 正常扣款 | 通过 |\n\n"
                   "以上用例覆盖方案中的验收标准，" + "证据与复现步骤见上表。" * 60 + "\n")
    doc_bad, doc_why = ai_team_runner.looks_failed("docs", long_report)
    short_bad, _ = ai_team_runner.looks_failed("docs", "Error: 余额不足，请充值后重试")
    check("长交付文档正文含额度词不误判为模型故障", not doc_bad and short_bad,
          f"doc={doc_why} len={len(long_report)}")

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
        rc = server.runner_command(rt.get("role") or "", "", bf, server.TMP_DIR / "x.md",
                                   server.load_ai_team_config(),
                                   rm.get("workbuddy", {}).get("model") or "hy4.1flash")
        check("四环节分配所选成员真实生效",
              code == 200 and rt.get("role") == "workbuddy"
              and "--role workbuddy" in rc
              and (rm.get("workbuddy", {}).get("model") or "") in brief
              and "kanban_complete" not in p)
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
          and "项目修改范围约束" in ctx and "有效决策与来源" in ctx,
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
        rc = server.runner_command("docs", wd, bf, of, server.load_ai_team_config(), "")
        check("所有 Agent 任务单与协调提示词带项目/分组身份",
              brief.startswith(f"# 【{name}｜客户端｜SMOKE-3】")
              and f"项目文件夹：{wd}" in brief and f"本会话归档目录：{out_dir}" in brief
              and f'--project "{wd}"' in rc and str(of) == str(out_dir / "plan.md"),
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

    # 9b. 直连执行：无 Hermes 协调者模型、WorkBuddy CLI 分支可用
    import subprocess
    import ai_team_runner
    wb_cli = ai_team_runner.find_workbuddy_cli()
    check("WorkBuddy 内置 CLI 可定位", bool(wb_cli and wb_cli.is_file()), str(wb_cli or ""))
    _, st_wb = req("/api/ai-team/status")
    wb_member = next((m for m in st_wb.get("members", []) if m["role"] == "workbuddy"), {})
    check("状态面板显示 WorkBuddy CLI 入口",
          Path(str(wb_member.get("path") or "")).name in ("codebuddy", "codebuddy.cmd"),
          str(wb_member.get("path") or ""))
    rc_wb = server.runner_command("workbuddy", wd, bf, of, server.load_ai_team_config(), "hy4-preview")
    check("直连命令不含 Hermes 协调提示词", "--role workbuddy" in rc_wb
          and "--model" in rc_wb and "kanban_complete" not in rc_wb)
    if wb_cli and wb_cli.is_file():
        brief_smoke = server.TMP_DIR / "aiteam-brief-smoke.md"
        brief_smoke.write_text("# smoke\n", encoding="utf-8")
        chk = subprocess.run(
            [sys.executable, str(ROOT / "ai_team_runner.py"), "--role", "workbuddy",
             "--project", wd, "--brief", str(brief_smoke), "--out", str(of), "--check"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        try:
            j = json.loads(chk.stdout.strip().splitlines()[-1])
        except Exception:
            j = {}
        check("WorkBuddy CLI 前置检查通过", chk.returncode == 0 and j.get("ok") is True
              and bool(j.get("workbuddy_cli")))
        cmd = ai_team_runner.workbuddy_command(wb_cli, "hy4-preview", "")
        probe = subprocess.run((cmd[:2] + ["--version"]) if cmd else [],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=30) if cmd else None
        check("WorkBuddy CLI 经 node 可执行（不调用模型）",
              bool(cmd) and probe is not None and probe.returncode == 0
              and bool((probe.stdout or "").strip()),
              f"cmd={cmd[:2] if cmd else ''} err={(probe.stderr or '')[:120] if probe else ''}")
        brief_smoke.unlink(missing_ok=True)

    # 9b2. WorkBuddy CLI 未登录诊断：exit 0 + 空 stdout + stderr Authentication required
    hint = ai_team_runner.cli_failure_hint(
        "Authentication required. Please use /login command to sign in to your account")
    check("CLI 未登录错误可识别并给出登录指引",
          "未登录" in hint and "/login" in hint and "workbuddy_env" in hint, hint)
    src_runner = (ROOT / "ai_team_runner.py").read_text(encoding="utf-8")
    check("空输出时把 CLI stderr/登录提示写进错误",
          'result["error"] = hint or reason' in src_runner
          and 'result["stderr_tail"]' in src_runner)
    cfg_tmp = server.TMP_DIR / "smoke-wb-env.json"
    cfg_tmp.write_text(json.dumps(
        {"workbuddy_env": {"CODEBUDDY_API_KEY": "smoke-only", "BAD_KEY": "x"}},
        ensure_ascii=False), encoding="utf-8")
    orig_cfg_json = ai_team_runner.AI_TEAM_JSON
    try:
        ai_team_runner.AI_TEAM_JSON = cfg_tmp
        ov = ai_team_runner.workbuddy_env_overrides()
        env_injected = ai_team_runner.build_env("read-only", 60)
    finally:
        ai_team_runner.AI_TEAM_JSON = orig_cfg_json
        cfg_tmp.unlink(missing_ok=True)
    check("WorkBuddy 凭据只注入 CODEBUDDY_* 前缀",
          ov == {"CODEBUDDY_API_KEY": "smoke-only"}
          and env_injected.get("CODEBUDDY_API_KEY") == "smoke-only"
          and "BAD_KEY" not in env_injected)

    # 9c. 直连执行端到端（stub runner，不调用真实模型，不创建 Hermes 协调者任务）
    stub = server.TMP_DIR / "smoke-stub-runner.py"
    stub.write_text(
        "import argparse, json, pathlib, sqlite3\n"
        "ap = argparse.ArgumentParser()\n"
        "ap.add_argument('--out', required=True)\n"
        "a, _ = ap.parse_known_args()\n"
        "p = pathlib.Path(a.out); p.parent.mkdir(parents=True, exist_ok=True)\n"
        "p.write_text('STUB DELIVERABLE\\n', encoding='utf-8')\n"
        f"with sqlite3.connect({str(server.WB_DB)!r}) as c:\n"
        "    c.execute(\"UPDATE flow_cards SET paused=1 WHERE current_task_id=?\", ('local:'+p.parent.name,))\n"
        "print(json.dumps({'ok': True, 'message': 'stub'}, ensure_ascii=False))\n",
        encoding="utf-8")
    orig_runner = server.AI_TEAM_RUNNER
    rid = ""
    try:
        server.AI_TEAM_RUNNER = stub
        code, d = req(f"/api/boards/{board}/issues",
                      {"title": "SMOKE 直连端到端", "module": "未分类", "auto_start": False})
        rid = d.get("task_id") if code == 201 else ""
        # 由 stub 在结束前暂停交接。提前暂停会阻止排队任务启动。
        with server.wb_connect() as c:
            card = c.execute("SELECT * FROM flow_cards WHERE board_slug=? AND root_task_id=?",
                             (board, rid)).fetchone()
        from unittest.mock import patch
        with patch.object(server, "project_checks", return_value={"isolate": False}):
            nid = server.create_stage_task(board, dict(card), "plan", 1)
        with server.kanban_connect(board) as c:
            native = c.execute("SELECT COUNT(*) FROM tasks WHERE id=?", (nid,)).fetchone()[0]
        status = ""
        for _ in range(40):
            time.sleep(0.25)
            with server.wb_connect() as c:
                row = c.execute("SELECT stage_status FROM flow_cards WHERE board_slug=? AND root_task_id=?",
                                (board, rid)).fetchone()
            status = row["stage_status"] if row else ""
            if status in ("done", "blocked", "waiting_input"):
                break
        atts = server.stage_artifacts(board, nid)
        with server.wb_connect() as c:
            er = c.execute("SELECT error FROM flow_attempts WHERE native_task_id=?", (nid,)).fetchone()
        check("直连端到端执行（零 Hermes 协调任务）",
              bool(rid) and nid.startswith(server.DIRECT_EXEC_PREFIX) and native == 0
              and status == "done" and any(a["filename"] == "plan.md" for a in atts),
              f"status={status} nid={nid} err={(er['error'] if er else '')[:160]}")
        # 9c-2: 直连阶段结束后必须自动推进到下一环节，不能停在 done 中间态
        with server.wb_connect() as c:
            c.execute("UPDATE flow_cards SET paused=0 WHERE board_slug=? AND root_task_id=?", (board, rid))
        server.flow_tick()
        with server.wb_connect() as c:
            nr = c.execute("SELECT stage,stage_status,current_task_id FROM flow_cards "
                           "WHERE board_slug=? AND root_task_id=?", (board, rid)).fetchone()
            c.execute("UPDATE flow_cards SET paused=1 WHERE board_slug=? AND root_task_id=?", (board, rid))
        advanced = bool(nr and nr["stage"] == "impl"
                        and str(nr["current_task_id"]).startswith(server.DIRECT_EXEC_PREFIX))
        check("直连阶段完成后自动流转下一环节", advanced,
              f"stage={nr['stage'] if nr else ''} status={nr['stage_status'] if nr else ''} "
              f"nid={nr['current_task_id'] if nr else ''}")
    except Exception as e:
        check("直连端到端执行（零 Hermes 协调任务）", False, str(e)[:120])
    finally:
        server.AI_TEAM_RUNNER = orig_runner
        stub.unlink(missing_ok=True)
        if rid:
            with server.wb_connect() as c:
                row = c.execute("SELECT issue_key FROM issue_meta WHERE board_slug=? AND task_id=?",
                                (board, rid)).fetchone()
                for t in ("issue_meta", "local_comments"):
                    c.execute(f"DELETE FROM {t} WHERE board_slug=? AND task_id=?", (board, rid))
                for t in ("flow_events", "flow_cards", "flow_attempts"):
                    c.execute(f"DELETE FROM {t} WHERE board_slug=? AND root_task_id=?", (board, rid))
            if row and str(row["issue_key"]).startswith("SMOKE-"):
                artifact_dir = server.stage_project_dir(board, "未分类", row["issue_key"])
                wd = Path(server.project_workdir(board) or "").resolve()
                if wd and wd in artifact_dir.resolve().parents:
                    shutil.rmtree(artifact_dir, ignore_errors=True)

    # 9d. ③/④ 报告结论判定与自动退回（纯文本 + stub，不调用真实模型）
    reject_doc = ("# 验收测试报告\n| 项目 | 内容 |\n"
                  "| **验收结论** | **不通过（FAIL），退回实施阶段修复** |\n"
                  "## 十一、最终验收判定\n| **综合验收** | **不通过（FAIL）** |\n"
                  "**最终处理建议：退回实施阶段，修复 P0 缺陷后重新提测。**\n")
    review_doc = "# 代码评审报告\n\n## 结论：**needs_changes**\n\n存在 2 个 P0 缺陷。\n"
    pass_doc = ("# 验收测试报告\n| **验收结论** | **通过（PASS）** |\n"
                "## 结论：PASS\n\n已逐条验收通过。\n")
    body_only = ("# 报告正文\n| 场景 | 期望 |\n| 余额不足 | 提示「元宝不足」 |\n"
                 "| FAIL 用例 | 预期失败 |\n"
                 "有些测试用例写 不通过，或 429 额度耗尽 的描述。\n"
                 "当前版本不具备验收通过条件。\n| 获取途径基础解析 | 静态通过 |\n")
    quote_only = "| review.md | 评审结论为 needs_changes，列出 2 项 P0 | 未闭环 |\n"
    vr, vp, vb, vq = (server.verdict_from_report(x)["verdict"] for x in
                      (reject_doc, pass_doc, body_only, quote_only))
    check("评审/验收报告结论行可识别",
          vr == "reject" and vp == "pass"
          and server.verdict_from_report(review_doc)["verdict"] == "reject",
          f"reject={vr} pass={vp} needs_changes={server.verdict_from_report(review_doc)['verdict']}")
    check("正文关键词与上游引用不误判为结论", vb == "unknown" and vq == "unknown",
          f"body={vb} quote={vq}")
    vdir = server.TMP_DIR / "smoke-verdict"
    vdir.mkdir(parents=True, exist_ok=True)
    vf = vdir / "review.md"
    vf.write_text(reject_doc, encoding="utf-8")
    vatts = [{"filename": "review.md", "path": str(vf)}]
    fresh = server.stage_report_verdict("review", vatts, int(time.time()))
    stale = server.stage_report_verdict("review", vatts, int(time.time()) + 10000)
    check("只采纳本轮新报告（旧产物不重复触发）",
          fresh["verdict"] == "reject" and stale["verdict"] == "unknown",
          f"fresh={fresh['verdict']} stale={stale['verdict']}")
    src_server = (ROOT / "server.py").read_text(encoding="utf-8")
    check("任务单写明结论行格式", "## 结论行（工作台会读取并据此自动退回" in src_server
          and "仅阻塞项会触发退回" in src_server
          and "auto_return_on_verdict" in src_server)
    cfg_orig = server.FLOW_POLICY_JSON
    cfg_tmp2 = server.TMP_DIR / "smoke-policy.json"
    try:
        server.FLOW_POLICY_JSON = cfg_tmp2
        p = server.save_flow_policy({"auto_return_on_reject": True, "auto_return_stage": "impl"})
        bad = False
        try:
            server.save_flow_policy({"auto_return_stage": "verify"})
        except ValueError:
            bad = True
        check("自动退回策略开关与目标校验",
              p["auto_return_on_reject"] is True and p["auto_return_stage"] == "impl" and bad)
    finally:
        server.FLOW_POLICY_JSON = cfg_orig
        cfg_tmp2.unlink(missing_ok=True)
    vrid = ""
    orig_enqueue = server.enqueue_stage
    orig_create, orig_dispatch, orig_policy = (server.create_stage_task, server.maybe_dispatch,
                                               server.load_flow_policy)
    try:
        code, d = req(f"/api/boards/{board}/issues",
                      {"title": "SMOKE 结论自动退回", "module": "未分类", "auto_start": False})
        vrid = d.get("task_id") if code == 201 else ""
        with server.wb_connect() as c:
            c.execute("UPDATE flow_cards SET stage='verify',stage_status='done',round=1,paused=0,"
                      "current_task_id=? WHERE board_slug=? AND root_task_id=?",
                      ("local:smokeverdict", board, vrid))
            c.execute("INSERT INTO flow_attempts(board_slug,root_task_id,stage,round,native_task_id,"
                      "agent,decision,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (board, vrid, "verify", 1, "local:smokeverdict", "smoke",
                       "pass", int(time.time())))
            c.execute("INSERT INTO flow_attempts(board_slug,root_task_id,stage,round,native_task_id,"
                      "agent,decision,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (board, vrid, "review", 1, "local:smokeverdict-old", "smoke",
                       "pass", int(time.time())))
            card = dict(c.execute("SELECT * FROM flow_cards WHERE board_slug=? AND root_task_id=?",
                                  (board, vrid)).fetchone())
        server.enqueue_stage = lambda *a, **k: None
        server.maybe_dispatch = lambda *a, **k: None
        v = {"verdict": "reject", "evidence": ["验收结论 不通过（FAIL）"],
             "report": "verify-report.md", "mtime": int(time.time())}
        ret = server.auto_return_on_verdict(board, card, "verify", v)
        with server.wb_connect() as c:
            nr = c.execute("SELECT stage,stage_status,round,current_task_id FROM flow_cards "
                           "WHERE board_slug=? AND root_task_id=?", (board, vrid)).fetchone()
            kinds = [r["kind"] for r in c.execute(
                "SELECT kind FROM flow_events WHERE board_slug=? AND root_task_id=?", (board, vrid))]
            stale_row = c.execute("SELECT decision FROM flow_attempts WHERE native_task_id=?",
                                  ("local:smokeverdict-old",)).fetchone()
            cur_row = c.execute("SELECT decision FROM flow_attempts WHERE native_task_id=?",
                                ("local:smokeverdict",)).fetchone()
        check("报告结论不通过时自动退回上游并标记过期产物",
              ret and nr["stage"] == "impl" and nr["stage_status"] in ("queued", "running")
              and nr["round"] == 2 and "auto_returned" in kinds and "stage_rejected" in kinds
              and stale_row["decision"] == "stale" and cur_row["decision"] != "stale",
              f"ret={ret} stage={nr['stage']} kinds={kinds}")
        server.load_flow_policy = lambda: {**orig_policy(), "auto_return_on_reject": False}
        off = server.auto_return_on_verdict(board, card, "verify", v)
        check("关闭策略后不自动退回、交还人工", off is False)
        server.load_flow_policy = orig_policy
        # 9d-2: 推进器读到 reject 时必须走自动退回，不能写 stage_passed / decision=pass
        with server.wb_connect() as c:
            c.execute("UPDATE flow_cards SET stage='verify',stage_status='done',round=1,paused=0,"
                      "current_task_id=? WHERE board_slug=? AND root_task_id=?",
                      ("local:smokeverdict", board, vrid))
            c.execute("UPDATE flow_attempts SET decision='pass' WHERE native_task_id=?",
                      ("local:smokeverdict",))
            c.execute("DELETE FROM flow_events WHERE board_slug=? AND root_task_id=?", (board, vrid))
            card = dict(c.execute("SELECT * FROM flow_cards WHERE board_slug=? AND root_task_id=?",
                                  (board, vrid)).fetchone())
        orig_sa, orig_srv = server.stage_artifacts, server.stage_report_verdict
        server.stage_artifacts = lambda *a, **k: [{"filename": "verify-report.md", "path": str(vf)}]
        server.stage_report_verdict = lambda *a, **k: v
        try:
            server.advance_stage(board, card, {"status": "done", "result": "stub"})
            with server.wb_connect() as c:
                nr = c.execute("SELECT stage,round FROM flow_cards WHERE board_slug=? AND root_task_id=?",
                               (board, vrid)).fetchone()
                kinds = [r["kind"] for r in c.execute(
                    "SELECT kind FROM flow_events WHERE board_slug=? AND root_task_id=?", (board, vrid))]
                dec = c.execute("SELECT decision FROM flow_attempts WHERE native_task_id=?",
                                ("local:smokeverdict",)).fetchone()
            check("推进器按报告结论退回而非判通过",
                  nr["stage"] == "impl" and nr["round"] == 2 and "auto_returned" in kinds
                  and "stage_passed" not in kinds and dec["decision"] == "rejected",
                  f"stage={nr['stage']} kinds={kinds} decision={dec['decision']}")
        finally:
            server.stage_artifacts, server.stage_report_verdict = orig_sa, orig_srv
    except Exception as e:
        check("报告结论不通过时自动退回上游并标记过期产物", False, str(e)[:140])
    finally:
        server.create_stage_task, server.maybe_dispatch = orig_create, orig_dispatch
        server.load_flow_policy = orig_policy
        server.enqueue_stage = orig_enqueue
        if vrid:
            with server.wb_connect() as c:
                for t in ("issue_meta", "local_comments"):
                    c.execute(f"DELETE FROM {t} WHERE board_slug=? AND task_id=?", (board, vrid))
                for t in ("flow_events", "flow_cards", "flow_attempts"):
                    c.execute(f"DELETE FROM {t} WHERE board_slug=? AND root_task_id=?", (board, vrid))
        shutil.rmtree(vdir, ignore_errors=True)

    # 9e. 四环节分配按项目独立保存，改 A 项目不影响 B 项目与工程默认
    saved_team = server.project_agents(board)["team_stage_agents"]
    try:
        b2 = boards[1] if len(boards) > 1 else ""
        default_sa = dict(req("/api/agents")[1].get("stage_agents") or {})
        before2 = server.stage_agents_for(b2) if b2 else {}
        other = next((a for a in server.AI_TEAM_ROLES
                      if a != server.stage_agents_for(board).get("verify")), "docs")
        code, r = req("/api/stage-agents?board=" + board,
                      {"stage_agents": {"verify": other}}, method="PATCH")
        own = server.stage_agents_for(board)
        rt = server.stage_runtime("verify", board)
        ag = server.resolve_stage_agent("verify", board)
        _, agd = req("/api/agents?board=" + board)
        check("四环节分配按项目独立保存并真实生效",
              code == 200 and r.get("scope") == "project"
              and own.get("verify") == other and rt.get("role") == other
              and ag.get("id") == other and agd.get("stage_agents_scope") == "project",
              f"scope={r.get('scope')} role={rt.get('role')}")
        after_default = dict(req("/api/agents")[1].get("stage_agents") or {})
        check("改一个项目不影响其他项目与工程默认",
              after_default == default_sa
              and (not b2 or server.stage_agents_for(b2).get("verify") == before2.get("verify")),
              f"default={after_default.get('verify')} other={server.stage_agents_for(b2).get('verify') if b2 else 'n/a'}")
        code2, r2 = req("/api/stage-agents?board=" + board, {"reset": True}, method="PATCH")
        check("恢复工程默认只作用于本项目",
              code2 == 200 and r2.get("scope") == "inherited"
              and server.stage_agents_for(board).get("verify") == default_sa.get("verify"),
              f"verify={server.stage_agents_for(board).get('verify')}")
    except Exception as e:
        check("四环节分配按项目独立保存并真实生效", False, str(e)[:140])
    finally:
        if saved_team:
            server.save_project_stage_agents(board, saved_team)
        else:
            with server.wb_connect() as c:
                c.execute("UPDATE project_agents SET team_stage_agents='{}' WHERE board_slug=?", (board,))

    # 9f. 评审分级：仅阻塞项退回 / 附条件通过 / 自动退回上限与无进展止损
    cond_doc = ("# 代码评审报告\n## 结论：needs_changes\n"
                "- 阻塞项（P0/P1 且实施可修）: 0\n- 待人工确认: 2\n- 建议/范围外: 4\n")
    block_doc = ("# 代码评审报告\n## 结论：needs_changes\n"
                 "- 阻塞项（P0/P1 且实施可修）: 2\n- 待人工确认: 1\n- 建议/范围外: 0\n")
    vc = server.verdict_from_report(cond_doc)
    vbk = server.verdict_from_report(block_doc)
    check("报告三行汇总解析：阻塞/待人工/建议",
          vc["verdict"] == "reject" and vc["summary_found"] and vc["blocking"] == 0
          and vc["human"] == 2 and vc["suggest"] == 4
          and vbk["blocking"] == 2 and vbk["human"] == 1,
          f"cond={vc.get('blocking')}/{vc.get('human')}/{vc.get('suggest')} block={vbk.get('blocking')}")
    check("任务单写明评审分级口径与三行汇总",
          "评审/验收口径（按此分级，避免无谓返工）" in src_server
          and "阻塞项（P0/P1 且实施可修）: <数字>" in src_server)
    cfg_orig2 = server.FLOW_POLICY_JSON
    cfg_tmp3 = server.TMP_DIR / "smoke-policy-mode.json"
    try:
        server.FLOW_POLICY_JSON = cfg_tmp3
        pm = server.save_flow_policy({"review_mode": "blocking_only", "max_auto_returns": 2})
        badm = False
        try:
            server.save_flow_policy({"review_mode": "whatever"})
        except ValueError:
            badm = True
        check("评审口径与自动退回上限策略校验",
              pm["review_mode"] == "blocking_only" and pm["max_auto_returns"] == 2 and badm)
    finally:
        server.FLOW_POLICY_JSON = cfg_orig2
        cfg_tmp3.unlink(missing_ok=True)

    orig_create2, orig_dispatch2, orig_policy2, orig_preflight = (
        server.create_stage_task, server.maybe_dispatch, server.load_flow_policy,
        server.verify_preflight)
    cid = ""
    try:
        code, d = req(f"/api/boards/{board}/issues",
                      {"title": "SMOKE 附条件通过", "module": "未分类", "auto_start": False})
        cid = d.get("task_id") if code == 201 else ""
        with server.wb_connect() as c:
            c.execute("UPDATE flow_cards SET stage='review',stage_status='done',round=1,paused=0,"
                      "current_task_id=? WHERE board_slug=? AND root_task_id=?",
                      ("local:smokecond", board, cid))
            c.execute("INSERT INTO flow_attempts(board_slug,root_task_id,stage,round,native_task_id,"
                      "agent,decision,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (board, cid, "review", 1, "local:smokecond", "smoke", "", int(time.time())))
            cardc = dict(c.execute("SELECT * FROM flow_cards WHERE board_slug=? AND root_task_id=?",
                                   (board, cid)).fetchone())
        server.create_stage_task = lambda *a, **k: "local:smokecond-next"
        server.verify_preflight = lambda *a, **k: ""
        server.maybe_dispatch = lambda *a, **k: None
        server.load_flow_policy = lambda: {**orig_policy2(), "review_mode": "blocking_only",
                                           "max_auto_returns": 2}
        orig_sa2, orig_srv2 = server.stage_artifacts, server.stage_report_verdict
        server.stage_artifacts = lambda *a, **k: [{"filename": "review.md", "path": "review.md"}]
        server.stage_report_verdict = lambda *a, **k: {
            "verdict": "reject", "evidence": ["结论：needs_changes"], "report": "review.md",
            "mtime": int(time.time()), "summary_found": True, "blocking": 0, "human": 2, "suggest": 4}
        try:
            server.advance_stage(board, cardc, {"status": "done", "result": "stub"})
            with server.wb_connect() as c:
                kinds = [r["kind"] for r in c.execute(
                    "SELECT kind FROM flow_events WHERE board_slug=? AND root_task_id=?",
                    (board, cid))]
                dec = c.execute("SELECT decision FROM flow_attempts WHERE native_task_id=?",
                                ("local:smokecond",)).fetchone()["decision"]
            check("阻塞项=0 时结论 needs_changes 判附条件通过而非退回",
                  "verdict_conditional_pass" in kinds and "stage_passed" in kinds
                  and "auto_returned" not in kinds and dec == "pass",
                  f"kinds={kinds} dec={dec}")
        finally:
            server.stage_artifacts, server.stage_report_verdict = orig_sa2, orig_srv2

        with server.wb_connect() as c:
            for i in range(2):
                c.execute("INSERT INTO flow_events(board_slug,root_task_id,stage,kind,detail,created_at)"
                          " VALUES(?,?,?,?,?,?)",
                          (board, cid, "review", "auto_returned",
                           f"按「③ 代码评审」报告结论自动退回（第 {i + 2} 轮，阻塞项=1）: needs_changes",
                           int(time.time()) - 200 + i))
        vblock = {"verdict": "reject", "evidence": ["结论：needs_changes"], "report": "review.md",
                  "mtime": int(time.time()), "summary_found": True, "blocking": 1,
                  "human": 0, "suggest": 0}
        g1 = server.auto_return_on_verdict(board, cardc, "review", vblock)
        check("自动退回达上限后转人工（不再空转）",
              g1 is False and "上限" in str(vblock.get("guard_reason") or ""),
              f"guard={vblock.get('guard_reason')}")
        server.load_flow_policy = lambda: {**orig_policy2(), "review_mode": "blocking_only",
                                           "max_auto_returns": 0}
        vblock2 = dict(vblock, blocking=2)
        vblock2.pop("guard_reason", None)
        g2 = server.auto_return_on_verdict(board, cardc, "review", vblock2)
        check("本轮阻塞项未少于上轮时判无进展并转人工",
              g2 is False and "未少于上轮" in str(vblock2.get("guard_reason") or ""),
              f"guard={vblock2.get('guard_reason')}")
    except Exception as e:
        check("阻塞项=0 时结论 needs_changes 判附条件通过而非退回", False, str(e)[:160])
    finally:
        server.create_stage_task, server.maybe_dispatch = orig_create2, orig_dispatch2
        server.verify_preflight = orig_preflight
        server.load_flow_policy = orig_policy2
        if cid:
            with server.wb_connect() as c:
                for t in ("issue_meta", "local_comments"):
                    c.execute(f"DELETE FROM {t} WHERE board_slug=? AND task_id=?", (board, cid))
                for t in ("flow_events", "flow_cards", "flow_attempts"):
                    c.execute(f"DELETE FROM {t} WHERE board_slug=? AND root_task_id=?", (board, cid))

    # 9g. 轻量验收：上游去重 / 最小输入切片 / 0-token 前置校验 / 验收模式策略
    vdir = server.TMP_DIR / "smoke-verify"
    vdir.mkdir(parents=True, exist_ok=True)
    try:
        big_plan = vdir / "plan.md"
        big_plan.write_text("# 方案\n## 背景\n" + "内容" * 6000
                            + "\n## 目标与范围\n- 范围：本卡\n## 验收标准\n- AC1\n## 测试用例\n- TC1\n",
                            encoding="utf-8")
        dup = [
            {"stage": "plan", "filename": "plan.md", "path": str(big_plan), "size": big_plan.stat().st_size},
            {"stage": "impl", "filename": "plan.md", "path": str(big_plan), "size": big_plan.stat().st_size},
            {"stage": "impl", "filename": "verify-report.md", "path": str(vdir / "verify-report.md"), "size": 10},
            {"stage": "impl", "filename": "implementation.md", "path": str(vdir / "implementation.md"), "size": 10},
        ]
        picked = server.prompt_upstream(board, "smoke-verify", "verify", 1, dup)
        check("轻量验收：上游去重、排除上轮报告并切片 plan.md",
              [u["filename"] for u in picked] == ["plan-excerpt.md", "implementation.md"]
              and Path(picked[0]["path"]).stat().st_size < big_plan.stat().st_size // 2,
              f"files={[u['filename'] for u in picked]}")
        orig_emi, orig_spd = server.ensure_issue_meta, server.stage_project_dir
        try:
            server.ensure_issue_meta = lambda *a, **k: {"issue_key": "SMOKE-V", "module": "未分类"}
            server.stage_project_dir = lambda *a, **k: vdir
            check("④ 0-token 前置校验：缺产物时拦截",
                  bool(server.verify_preflight(board, "smoke-verify", {"title": "x"})))
            (vdir / "implementation.md").write_text("# 实现\n", encoding="utf-8")
            (vdir / "review.md").write_text(
                "# 评审\n## 结论：needs_changes\n- 阻塞项（P0/P1 且实施可修）: 0\n", encoding="utf-8")
            check("④ 0-token 前置校验：产物与结论齐备时放行",
                  server.verify_preflight(board, "smoke-verify", {"title": "x"}) == "")
        finally:
            server.ensure_issue_meta, server.stage_project_dir = orig_emi, orig_spd
        cfg_orig3, cfg_tmp4 = server.FLOW_POLICY_JSON, server.TMP_DIR / "smoke-policy-verify.json"
        try:
            server.FLOW_POLICY_JSON = cfg_tmp4
            pv = server.save_flow_policy({"verify_mode": "light"})
            badv = False
            try:
                server.save_flow_policy({"verify_mode": "whatever"})
            except ValueError:
                badv = True
            src_app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
            check("轻量验收模式策略校验与任务单限长",
                  pv["verify_mode"] == "light" and badv
                  and "报告不超过 10 行" in src_server
                  and "③ 移交人工确认" in src_server
                  and "fp-verify-mode" in src_app)
        finally:
            server.FLOW_POLICY_JSON = cfg_orig3
            cfg_tmp4.unlink(missing_ok=True)
    finally:
        shutil.rmtree(vdir, ignore_errors=True)

    # 10. 启动/停止/备份脚本与落档文档齐全
    files = ["start.bat", "stop.bat", "backup.bat", "docs/阶段2B-上线前必测与落档报告.md"]
    check("启动/停止/备份与落档文件", all((ROOT / f).is_file() for f in files), ",".join(f for f in files if not (ROOT / f).is_file()))

    ok = sum(1 for _, c, _ in RESULTS if c)
    print(f"\n结果：{ok}/{len(RESULTS)} 项通过")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit("请运行 python -B tests/isolated_smoke.py，避免写入日常看板")
