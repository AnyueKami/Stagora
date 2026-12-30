"""Durable parent task scheduler. A graph mutation and its audit entry commit together."""

import json
import os
from pathlib import Path
import re
import shutil
import time
import uuid

import card_workspace as ws
import managed_process as jobs
import operations as ops
import quality
import portfolio
import assurance
import validation as checks


def now():
    return int(time.time())


def load(c, slug, rid):
    r = c.execute(
        "SELECT * FROM flow_cards WHERE board_slug=? AND root_task_id=?", (slug, rid)
    ).fetchone()
    if not r:
        raise ValueError("卡片不存在")
    return dict(r), json.loads(r["graph"] or "{}")


def validate_action(card, action, data):
    if data.get("revision", card["revision"]) != card["revision"] or data.get(
        "expected", card["current_task_id"] or ""
    ) != (card["current_task_id"] or ""):
        raise ValueError("执行或版本已更新，请刷新")
    if card["graph"] and action not in ("approve", "revert"):
        raise ValueError("请在协作中心操作父任务")
    if (
        card["graph"]
        and action == "approve"
        and json.loads(card["graph"])["nodes"].get("_join", {}).get("state") != "passed"
    ):
        raise ValueError("联合验证未通过")
    stage, status = card["stage"], card["stage_status"]
    if (
        action == "start"
        and stage != "draft"
        or action == "approve"
        and (stage != "human" or status != "waiting_human")
    ):
        raise ValueError("当前阶段不支持此操作")
    if action in (
        "pause",
        "resume",
        "ask",
        "answer",
        "switch_model",
        "retry",
    ) and stage not in (
        "plan",
        "impl",
        "review",
        "verify",
    ):
        raise ValueError("当前没有可操作的执行")
    if (
        action == "resume"
        and not card["paused"]
        or action == "pause"
        and card["paused"]
    ):
        raise ValueError("请刷新暂停状态")
    if (
        action in ("ask", "switch_model")
        and status in ("queued", "running")
        and not str(card["current_task_id"]).startswith("local:")
    ):
        raise ValueError("请先在 Hermes 停止运行中的任务")


def publish(s, slug, card, archive, reverse):
    rid = card["root_task_id"]
    with s.wb_connect() as c:
        c.execute("BEGIN IMMEDIATE")
        current, _ = load(c, slug, rid)
        if (
            current["revision"] != card["revision"]
            or c.execute(
                "SELECT 1 FROM publication_log WHERE slug=? AND rid=?", (slug, rid)
            ).fetchone()
        ):
            raise ValueError("版本冲突或上次合入未核对")
        c.execute(
            "INSERT INTO publication_log VALUES(?,?,?,?)",
            (slug, rid, int(reverse), str(archive)),
        )
    source, target = Path(card["source_dir"]), Path(card["checkout"])
    try:
        ws.publish(source, target, archive, reverse)
    except Exception:
        with s.wb_connect() as c:
            c.execute("DELETE FROM publication_log WHERE slug=? AND rid=?", (slug, rid))
        raise
    finish_publication(s, slug, rid, reverse, card["revision"])


def finish_publication(s, slug, rid, reverse, revision):
    with s.wb_connect() as c:
        if not c.execute(
            "UPDATE flow_cards SET stage=?,stage_status=?,publication=?,updated_at=? WHERE board_slug=? AND root_task_id=? AND revision=?",
            (
                "human" if reverse else "done",
                "waiting_human" if reverse else "done",
                "reverted" if reverse else "applied",
                now(),
                slug,
                rid,
                revision,
            ),
        ).rowcount:
            raise ValueError("合入记录待恢复")
        c.execute("DELETE FROM publication_log WHERE slug=? AND rid=?", (slug, rid))


def recover(s):
    with s.wb_connect() as c:
        pending = c.execute("SELECT * FROM publication_log").fetchall()
        for r in c.execute("SELECT * FROM flow_cards WHERE graph!=''").fetchall():
            g = json.loads(r["graph"])
            changed = False
            for n in g["nodes"].values():
                if n["state"] == "running":
                    n.update(
                        state="passed" if n.get("reply") else "failed",
                        reason="上次运行中断，请核对后重试",
                    )
                    c.execute(
                        "UPDATE flow_attempts SET decision='interrupted',ended_at=?,error=? WHERE board_slug=? AND native_task_id=?",
                        (now(), n["reason"], r["board_slug"], n["run"]),
                    )
                    changed = True
            if changed:
                store(c, r, g, "中断恢复")
    for slug, rid, reverse, path in pending:
        with s.wb_connect() as c:
            card, _ = load(c, slug, rid)
        try:
            source, target, archive = (
                Path(card["source_dir"]),
                Path(card["checkout"]),
                Path(path),
            )
            try:
                ws.publish(source, target, archive, not reverse, check_only=True)
            except Exception:
                ws.publish(source, target, archive, reverse, check_only=True)
                with s.wb_connect() as c:
                    c.execute(
                        "DELETE FROM publication_log WHERE slug=? AND rid=?",
                        (slug, rid),
                    )
            else:
                finish_publication(s, slug, rid, reverse, card["revision"])
            s.flow_event(slug, rid, "human", "recovery", "已核对合入状态")
        except Exception as exc:
            s.flow_event(
                slug,
                rid,
                "human",
                "recovery_error",
                "请核对合入目标文件再重启：" + str(exc),
            )


def validate(plan):
    items = plan.get("nodes") if isinstance(plan, dict) else None
    if not isinstance(items, list) or not 1 <= len(items) <= 32:
        raise ValueError("需要 1–32 个节点")
    graph = {}
    for n in items:
        if (
            not isinstance(n, dict)
            or not re.fullmatch("[A-Za-z][a-zA-Z0-9_-]{0,39}", str(n.get("id", "")))
            or n["id"].lower() == "human"
            or n["id"] in graph
        ):
            raise ValueError("节点 ID 重复或无效")
        if n.get("role") not in ("code", "docs", "review", "workbuddy"):
            raise ValueError("角色应为 code/docs/review/workbuddy")
        for k in ("task", "deliverable"):
            if not isinstance(n.get(k), str) or not n[k].strip():
                raise ValueError("请填写任务和产物")
        for k in ("deps", "checks", "accept"):
            if not isinstance(n.get(k, []), list) or not all(
                isinstance(x, str) and x for x in n.get(k, [])
            ):
                raise ValueError("依赖、检查和验收项须为字符串数组")
        if not n.get("accept"):
            raise ValueError("节点缺少验收项")
        if not isinstance(n.get("model", ""), str):
            raise ValueError("模型名应为字符串")
        graph[n["id"]] = {
            k: n[k]
            for k in (
                "id",
                "task",
                "role",
                "deliverable",
                "accept",
                "checks",
                "deps",
                "model",
            )
            if k in n
        }
    result = {}
    while graph:
        ready = [k for k, n in graph.items() if set(n.get("deps", [])) <= result.keys()]
        if not ready:
            raise ValueError("循环或缺失依赖：" + ", ".join(graph))
        for k in ready:
            result[k] = dict(graph.pop(k), state="waiting")
    return result


def ancestors(nodes, key):
    required = set(nodes[key].get("deps", []))
    for k in reversed(nodes):
        if k in required:
            required.update(nodes[k].get("deps", []))
    return [k for k in nodes if k in required]


def store(c, card, g, detail):
    slug, rid = card["board_slug"], card["root_task_id"]
    nodes = g["nodes"]
    stage = "plan" if "_manager" in nodes else "impl"
    status = "running"
    reasons = []
    for key, n in nodes.items():
        if n["state"] == "waiting":
            blocked = [
                k
                for k in ancestors(nodes, key)
                if nodes[k]["state"] in ("failed", "cancelled", "question")
            ]
            pending = [k for k in n.get("deps", []) if nodes[k]["state"] != "passed"]
            n["reason"] = (
                "被阻塞 · " + ", ".join(blocked)
                if blocked
                else "等待 " + ", ".join(pending)
                if pending
                else "等待可用并发名额"
            )
        if n["state"] in ("failed", "question", "cancelled"):
            reasons.append(key + " · " + n.get("reason", ""))
    target = ""
    if nodes.get("_join", {}).get("state") == "passed" and all(
        n["state"] == "passed" for n in nodes.values()
    ):
        stage, status, target = "human", "waiting_human", nodes["_join"]["path"]
    elif g.get("trial") and not g.get("selected") and all(nodes[k]["state"] in ("passed","failed","cancelled")
            for k in ("trial_code","trial_docs")):
        status="waiting_input"
        reasons.append("请比较证据，选择通过的试验方案再联合验证")
    elif g.get("proposal"):
        stage, status = "plan", "waiting_input"
        reasons = ["请修订并批准拆分"]
    elif reasons:
        status = "blocked"
    if not c.execute(
        """UPDATE flow_cards SET graph=?,stage=?,stage_status=?,paused=?,blocked_reason=?,checkout=?,
          source_dir=?,updated_at=? WHERE board_slug=? AND root_task_id=? AND revision=? AND current_task_id IS NULL""",
        (
            json.dumps(g, ensure_ascii=False),
            stage,
            status,
            int(g.get("paused", False)),
            "；".join(reasons)[:900],
            target,
            g["source"],
            now(),
            slug,
            rid,
            card["revision"],
        ),
    ).rowcount:
        raise ValueError("协作状态已变化")
    c.execute(
        "INSERT INTO flow_events(board_slug,root_task_id,stage,kind,detail,created_at) VALUES(?,?,?,'graph',?,?)",
        (slug, rid, stage, ops.clean(detail)[:1000], now()),
    )


def action(s, slug, d):
    op, rid = d.get("op"), d.get("card", "")
    if str(op).startswith("v"):return portfolio.action(s,slug,d)
    with s.wb_connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if op == "rules":
            if c.execute(
                """SELECT 1 FROM flow_cards WHERE board_slug=? AND
                            (stage IN ('plan','impl','review','verify') AND stage_status IN ('queued','running','done')
                            OR EXISTS(SELECT 1 FROM flow_attempts a WHERE a.board_slug=? AND a.ended_at IS NULL))""",
                (slug, slug),
            ).fetchone():
                raise ValueError("有活动执行，请等待结束后再修改检查")
            checks.update_rules(s.DATA_DIR, slug, d.get("version"), d.get("edits"))
            return {"ok": True}
        if op == "history":
            scope = "*" if d.get("kind") == "shared" else slug
            items = (
                ops.resources(c, scope, True)
                .get(d.get("kind"), {})
                .get(d.get("name"), [])
            )
            return dict(ok=True, history=items)
        if op == "save":
            if d["kind"] == "policy":
                ops.validate_policy(d["body"])
                for role, model in d["body"].get("locks", {}).items():
                    if (
                        role not in s.AI_TEAM_ROLES
                        or model not in s.role_model_options(role)
                        or (
                            role in ("code", "review")
                            and model != s.role_model_options(role)[0]
                        )
                    ):
                        raise ValueError("锁定模型不在可用候选池")
            if d["kind"] == "template":
                validate(d["body"])
            ops.save(c, slug, d["kind"], d["name"], d.get("version", 0), d["body"])
            return {"ok": True}
        card, g = load(c, slug, rid)
        if c.execute(
            "SELECT 1 FROM native_pending WHERE slug=? AND rid=?", (slug, rid)
        ).fetchone():
            raise ValueError("原生任务交接中断，请重启核对")
        if d.get("revision") != card["revision"]:
            raise ValueError("任务已有变化，请刷新")
        if op == "clean":
            if c.execute(
                "SELECT 1 FROM publication_log WHERE slug=? AND rid=?", (slug, rid)
            ).fetchone():
                raise ValueError("合入或撤销未完成，不能清理")
            return cleanup(c, card, d)
        if (
            card["stage"] == "done"
            or c.execute(
                "SELECT 1 FROM publication_log WHERE slug=? AND rid=?", (slug, rid)
            ).fetchone()
        ):
            raise ValueError("已完成或合入状态待核对")
        key = d.get("key", "")
        text = ops.clean(str(d.get("text", "")).strip())[:1800]
        trial=op=="trial"
        if trial:
            if card["stage"]!="draft" or d.get("valuable") is not True:
                raise ValueError("仅限人工指定的高价值疑难任务")
            d=dict(d,plan=quality.trial_plan(s,c,card),template="高价值独立试验")
            op="launch"
        if op in ("manager", "launch"):
            portfolio.admission(s,c,slug,card)
            failed_manager = g.get("nodes", {}).get("_manager", {}).get("state") in (
                "failed",
                "cancelled",
            )
            if (
                card["stage"] != "draft"
                and not g.get("proposal")
                and not failed_manager
            ):
                raise ValueError("只能使用待定卡或待批准方案")
            wd = s.project_workdir(slug)
            if (
                not wd
                or not (Path(wd) / ".git").exists()
                or not s.load_ai_team_config().get("enabled", True)
            ):
                raise ValueError("协作需要绑定 Git 工程并开启直连")
            if op == "manager":
                nodes = {
                    "_manager": dict(
                        role="docs",
                        state="waiting",
                        task="仅返回 JSON 拆分方案，禁止修改工程。格式 "
                        + json.dumps(EXAMPLE, ensure_ascii=False)
                        + "。按实际需求拆分，验收项使用 AC 编号，角色 code/docs/review/workbuddy。",
                    )
                }
            else:
                nodes = validate(d["plan"])
                quality.freeze(s,c,card,d["plan"])
                rules = {r["name"] for r in checks.catalog(s.DATA_DIR, slug)}
                for n in nodes.values():
                    if set(n.get("checks", [])) - rules:
                        raise ValueError("未知本机检查：" + n["id"])
                    if n.get("model") and n["model"] not in s.role_model_options(
                        n["role"]
                    ):
                        raise ValueError("候选池无此模型")
                nodes["_join"] = dict(
                    state="waiting", deps=list(nodes), task="联合验证"
                )
            for n in nodes.values():
                if not n.get("deps"):
                    n["deps"] = ["_base"]
            if len(json.dumps(d.get("plan", {}))) > 100000:
                raise ValueError("拆分方案过长")
            g = dict(
                source=str(Path(wd).resolve()),
                template=str(d.get("template", "手工"))[:180],
                plan=d.get("plan", {}),
                nodes={"_base": dict(state="waiting", task="冻结工程基线"), **nodes},
            )
            if trial:
                g["trial"]=True
                g["nodes"]["_join"]["state"]="choice"
        elif not g:
            raise ValueError("尚无协作计划")
        elif op=="select_trial":
            nodes=g["nodes"]
            if (not g.get("trial") or g.get("selected") or card["paused"] or
                key not in ("trial_code","trial_docs") or nodes[key]["state"]!="passed" or
                any(nodes[k]["state"] not in ("passed","failed","cancelled") for k in ("trial_code","trial_docs"))):
                raise ValueError("请选择已结束且通过全部检查的独立试验")
            other="trial_docs" if key=="trial_code" else "trial_code"
            g["selected"]=key
            g["alternative"]=nodes.pop(other)
            nodes["_join"].update(deps=[key],state="waiting")
            c.execute("INSERT INTO flow_events(board_slug,root_task_id,stage,kind,detail,created_at) VALUES(?,?,?,'intervention',?,?)",
                      (slug,rid,card["stage"],"选择方案 "+key,now()))
        elif op in ("pause", "resume", "cancel"):
            if card["stage"] == "human":
                raise ValueError("已经进入验收")
            g["paused"] = op != "resume"
            if op == "cancel":
                for n in g["nodes"].values():
                    if n["state"] == "running":
                        jobs.stop(n["run"])
                        n.update(
                            state="passed" if n.get("reply") else "cancelled",
                            reason="人工停止",
                        )
                        c.execute(
                            "UPDATE flow_attempts SET decision='cancelled',ended_at=? WHERE board_slug=? AND native_task_id=?",
                            (now(), slug, n["run"]),
                        )
        elif op in ("retry", "answer", "escalate", "consult"):
            nodes = g["nodes"]
            n = nodes.get(key)
            if (
                not n
                or n["state"] not in ("failed", "question", "cancelled", "passed")
                or g.get("proposal")
            ):
                raise ValueError("此节点不可重试")
            if (
                op == "retry"
                and not text
                and n.get("round", 0) >= 3
                and n["state"] == "failed"
            ):
                raise ValueError("重复失败，请先填写调整要求")
            if op == "consult":
                target = nodes.get(n.get("to"))
                if (
                    n["state"] != "question"
                    or not target
                    or n.get("to") == "human"
                    or n.get("consult")
                    or now() > n["deadline"]
                ):
                    raise ValueError("咨询无效或已发出")
                n["consult"] = True
                nodes["_reply_" + uuid.uuid4().hex[:8]] = dict(
                    state="waiting",
                    deps=["_base"],
                    role=target["role"],
                    reply=key,
                    question_run=n["run"],
                    model=target.get("model"),
                    task="代表 "
                    + n["to"]
                    + " 回答 "
                    + key
                    + "，只返回答复，不修改文件。职责："
                    + target["task"]
                    + "。既有结论："
                    + target.get("summary", "")
                    + "。问题："
                    + n["reason"],
                )
            elif op == "escalate":
                if n["state"] != "question":
                    raise ValueError("没有待答问题")
                n["to"] = "human"
            else:
                if g.get("trial") and key=="_base" and g.get("selected"):
                    raise ValueError("已选定方案，不能替换试验基线")
                if n.get("reply"):
                    raise ValueError("请在提问节点操作")
                if (
                    card["publication"] == "reverted"
                    and any(
                        m.get("path") and not Path(m["path"]).is_dir()
                        for m in nodes.values()
                    )
                    and key != "_base"
                ):
                    raise ValueError("分支副本已清理，请从冻结基线重新启动所有分支")
                if op == "answer" and (not text or n["state"] != "question"):
                    raise ValueError("请回复待答问题")
                if d.get("model"):
                    if not n.get("role") or d["model"] not in s.role_model_options(
                        n["role"]
                    ):
                        raise ValueError("模型不在候选池")
                    n["model"] = d["model"]
                for k, m in nodes.items():
                    if m.get("reply"):
                        continue
                    if k == key or key in ancestors(nodes, k):
                        if m["state"] == "running":
                            raise ValueError("下游正在运行，请先停止")
                        if g.get("trial") and not g.get("selected") and k=="_join":
                            continue
                        m.update(state="waiting", reason="")
                n["feedback"] = text or n.get("feedback", "")
                n["consult"] = False
                g["paused"] = False
        else:
            raise ValueError("未知操作")
        if op not in ("manager","launch","select_trial") and not d.get("_automatic"):
            c.execute("INSERT INTO flow_events(board_slug,root_task_id,stage,kind,detail,created_at) VALUES(?,?,?,'manual_node',?,?)",
                      (slug,rid,card["stage"],op+" "+key,now()))
        store(c, card, g, f"{op} {key} {text}")
    tick(s)
    return {"ok": True}


EXAMPLE = {
    "nodes": [
        dict(
            id="client",
            role="code",
            task="客户端主流程",
            deliverable="客户端实现",
            deps=[],
            accept=["AC01 正常流程"],
        ),
        dict(
            id="server",
            role="code",
            task="服务端校验",
            deliverable="服务端实现",
            deps=[],
            accept=["AC02 异常拒绝"],
        ),
        dict(
            id="audit",
            role="review",
            task="检查客户端与服务端对接",
            deliverable="评审结论",
            deps=["client", "server"],
            accept=["AC01", "AC02"],
        ),
    ]
}


def tick(s):
    with s.FLOW_LOCK, s.wb_connect() as db:
        parents = db.execute(
            "SELECT board_slug,root_task_id FROM flow_cards WHERE graph!='' AND stage IN ('plan','impl') AND paused=0"
        ).fetchall()
        for slug, rid in parents:
            while True:
                with s.wb_connect() as c:
                    card, g = load(c, slug, rid)
                    if (
                        g.get("paused")
                        or g.get("proposal")
                        or card["stage"] not in ("impl", "plan")
                    ):
                        break
                    nodes = g["nodes"]
                    p = ops.policy(c, slug)
                    counts = dict(
                        c.execute(
                            """SELECT COALESCE(json_extract(NULLIF(a.dispatch,''),'$.role'),a.agent),count(*) FROM flow_attempts a JOIN flow_cards f
                          USING(board_slug,root_task_id) WHERE board_slug=? AND ended_at IS NULL
                          AND ((a.native_task_id=f.current_task_id AND f.stage_status='running') OR a.stage LIKE 'node:%') GROUP BY 1""",
                            (slug,),
                        )
                    )
                    for k, n in nodes.items():
                        if (
                            n["state"] == "question"
                            and n.get("to") != "human"
                            and n["deadline"] <= now()
                        ):
                            n.update(to="human", reason="咨询超时 · " + n["reason"])
                            store(c, card, g, "问题升级 " + k)
                            break
                    else:
                        if sum(counts.values()) >= p.get("parallel", 2):
                            break
                        for k, n in nodes.items():
                            if n["state"] != "waiting" or any(
                                nodes[j]["state"] != "passed" for j in n.get("deps", [])
                            ):
                                continue
                            if n.get("reply"):
                                asker = nodes[n["reply"]]
                                if (
                                    asker.get("run") != n["question_run"]
                                    or asker["state"] != "question"
                                    or asker.get("to") == "human"
                                    or now() >= asker["deadline"]
                                ):
                                    n.update(
                                        state="passed", reason="问题已关闭，跳过派发"
                                    )
                                    store(c, card, g, "取消过期咨询 " + k)
                                    break
                            role = n.get("role", "local")
                            if role!="local" and portfolio.member_busy(c,slug,role):continue
                            if counts.get(role, 0) >= p.get("profiles", {}).get(
                                role, {}
                            ).get("limit", 6):
                                continue
                            nid = "local:" + uuid.uuid4().hex[:12]
                            source = Path(g["source"])
                            path = source.parent / (source.name + ".stagora-" + nid[6:])
                            archive = (
                                s.DATA_DIR / "runs" / slug / rid / ".runs" / nid[6:]
                            )
                            n.update(
                                state="running",
                                run=nid,
                                path=str(path),
                                archive=str(archive),
                                round=n.get("round", 0) + 1,
                                reason="",
                            )
                            model = ""
                            try:
                                if role != "local":
                                    pool = s.role_model_options(role)
                                    model = ops.select_model(
                                        c,
                                        slug,
                                        role,
                                        pool[:1]
                                        if role in ("code", "review")
                                        else pool,
                                        n.get("model"),rid=rid,
                                    )
                            except ValueError as e:
                                n.update(
                                    state="passed" if n.get("reply") else "failed",
                                    reason=str(e),
                                )
                                store(c, card, g, k + " " + str(e))
                                break
                            n["executed"]=model
                            c.execute(
                                """INSERT INTO flow_attempts(board_slug,root_task_id,stage,round,native_task_id,agent,model,module,created_at,archive,checks)
                                      VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                                (
                                    slug,
                                    rid,
                                    "node:" + k,
                                    n["round"],
                                    nid,
                                    role,
                                    model,
                                    card["module"],
                                    now(),
                                    str(archive),
                                    '{"calls":0}',
                                ),
                            )
                            store(c, card, g, f"派发 {k} {nid} {model}")
                            c.commit()
                            try:
                                s.stage_executor(
                                    "impl" if role == "code" else "plan"
                                ).submit(execute, s, card, g, k, model)
                            except Exception as exc:
                                card, g = load(c, slug, rid)
                                reason = ops.clean(str(exc))[:500]
                                g["nodes"][k].update(state="failed", reason=reason)
                                c.execute(
                                    "UPDATE flow_attempts SET decision='fail',ended_at=?,error=? WHERE board_slug=? AND native_task_id=?",
                                    (now(), reason, slug, nid),
                                )
                                store(c, card, g, f"{k} 提交失败 {reason}")
                            break
                        else:
                            break


def run_member(s, card, g, key, model, root, dest, e):
    n = g["nodes"][key]
    slug, rid = card["board_slug"], card["root_task_id"]
    nid = n["run"]
    cfg = s.load_ai_team_config()
    if not cfg.get("enabled", True):
        raise ValueError("直连已禁用")
    with s.wb_connect() as c:
        memory = assurance.context(c,slug,rid)+"\n"+ops.memory(c, slug, card["module"], rid, card["title"] + n["task"])
    brief = dest / "brief.md"
    out = root / (".stagora-" + nid[6:] + ".md")
    if out.exists() or out.is_symlink():
        raise ValueError("输出路径冲突")
    upstream = "\n".join(
        k + " " + g["nodes"][k].get("summary", "")[:500] for k in n["deps"]
    )[:2500]
    prompt = "\n".join(
        [
            s.scope_block(slug),
            card["title"],
            card["body"],
            memory,
            "当前节点 " + key + " · " + n["task"],
            "交付 " + n.get("deliverable", ""),
            "验收 " + "；".join(n.get("accept", [])),
            "上游摘要 " + upstream,
            "补充意见 " + n.get("feedback", ""),
            "仅在当前目录工作，不提交 Git，不改外部文件。返回交付正文。",
            "评审或验收角色须写 ## 结论：PASS 或 needs_changes，并分行列出 阻塞项: 数字、待人工确认: 数字、建议/范围外: 数字。"
            if n["role"] in ("review", "workbuddy") and not n.get("reply")
            else "",
            "需澄清时仅返回 ASK human: 问题 或 ASK 节点ID: 问题。可咨询："
            + ",".join(k for k in g["nodes"] if not k.startswith("_")),
        ]
    )
    if n["role"] == "code":
        prompt += "\n只定点检查相关文件，避免全仓扫描。重复操作没有新证据时报告阻塞。"
        if n.get("round", 1) > 1:
            prompt += "\n按反馈局部修复，先核对当前基线和上游变更，不假设旧分支修改仍在。"
    move=n.get("move")
    takeover=move and move["action"]=="takeover"
    q=quality.check(s,slug,rid)
    if q:
        prompt+="\n独立方案与实验："+str(q.get("opinions",[]))+str(q["items"])
        prompt+="\n冻结验收："+str(q["required"])+"\n"+q.get("note","")
    if takeover:
        with s.wb_connect() as c:
            quality.validate_writer(s,c,slug,rid,move)
        prompt+=quality.diagnose(s,slug,rid,nid,root,dest,move,q)
    brief.write_text(prompt, encoding="utf8")
    spec = dict(
        role=n["role"],
        anchor=str(root),
        out=str(out),
        brief=str(brief),
        model=model,
        checkout="",
        timeout=int(cfg.get("timeout") or 1800),
        sandbox=cfg.get("docs_sandbox", "read-only"),
    )
    if move and move["action"]=="continue":
        quality.precheck(s,root,nid,move["role"],model)
    if takeover or move and move["action"]=="continue" or g.get("trial") and key=="trial_docs":
        spec.update(implement=True,sandbox="workspace-write")
    with s.FLOW_LOCK, s.wb_connect() as c:
        c.execute("BEGIN IMMEDIATE")
        quality.ensure_live(s,c,slug,rid,nid)
        quality.validate_writer(s,c,slug,rid,move)
        if g.get("trial") and key=="trial_docs" and "docs" not in ops.policy(c,slug).get("writers",[]):
            raise ValueError("独立试验写入授权已撤销")
        current = load(c, slug, rid)[1]["nodes"][key]
        if current["run"] != nid or current["state"] != "running":
            raise ValueError("本轮已停止")
        if current.get("reply"):
            asker = load(c, slug, rid)[1]["nodes"][current["reply"]]
            if (
                asker.get("run") != current["question_run"]
                or asker["state"] != "question"
                or asker.get("to") == "human"
                or now() >= asker["deadline"]
            ):
                raise ValueError("问题已关闭，跳过派发")
        portfolio.admission(s,c,slug,card)
        ops.select_model(c,slug,n["role"],s.role_model_options(n["role"]),model)
        ops.guard(c, slug, rid, model)
        e.update(calls=1, role=n["role"], input_chars=len(prompt),references=assurance.reference_snapshot(c,slug,card["module"],prompt))
        limits = ops.runner_limits(c, slug, rid, e, current.get("round", 1) > 1)
        c.execute(
            "UPDATE flow_attempts SET checks=? WHERE board_slug=? AND native_task_id=?",
            (json.dumps(e), slug, nid),
        )
    p = jobs.run(
        nid,
        "执行 " + key,
        s.execution_args(spec) + limits,
        spec["timeout"] + 120,
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf8",
        errors="replace",
    )
    info = json.loads(p.stdout.strip().splitlines()[-1]) if p.stdout.strip() else {}
    e.update(ops.usage(info))
    if q:
        quality.runtime(e,info,model)
    if p.returncode or not info.get("ok") or not out.is_file():
        raise ValueError(info.get("error") or p.stderr[-500:] or "无交付物")
    if out.is_symlink() or out.resolve().parent != root:
        raise ValueError("交付文件路径无效")
    text = out.read_text(encoding="utf8").strip()
    shutil.copyfile(out, dest / "result.md")
    out.unlink()
    e["output_chars"] = len(text)
    if not text:
        raise ValueError("交付物为空")
    return text


def execute(s, card, g, key, model):
    slug, rid = card["board_slug"], card["root_task_id"]
    nodes = g["nodes"]
    n = nodes[key]
    nid, root, dest = n["run"], Path(n["path"]), Path(n["archive"])
    source = Path(g["source"])
    e = dict(calls=0, rows=[])
    update = dict(state="passed", reason="", to="")
    proposal = None
    try:
        dest.mkdir(parents=True, exist_ok=False)
        if source != Path(s.project_workdir(slug)).resolve():
            raise ValueError("工程路径已改变")
        q=quality.check(s,slug,rid)
        if q:
            e.update(contract=q["version"],required=q["required"])
        if key == "_base":
            with s.PROJECT_LOCKS[os.path.normcase(str(source))]:
                update["bytes"] = ws.capacity(source, len(nodes))
                ws.prepare(source, root)
            ws.record(root, dest, nid)
            if "_manager" not in nodes:
                if q:
                    quality.preflight(s,slug,rid,nid,root,dest,"",json.dumps(g["plan"],ensure_ascii=False))
                update["baseline"] = checks.before_changes(
                    root,
                    s.project_checks(slug),
                    checks.catalog(s.DATA_DIR, slug),
                    dest,
                    nid,
                )
                ws.verify(root, dest)
        else:
            base = nodes["_base"]
            ws.check_base(Path(base["path"]), Path(base["archive"]))
            ws.capacity(Path(base["path"]), 1, base.get("bytes"))
            ws.prepare(
                Path(base["path"]),
                root,
                frozen=ws.version(Path(base["archive"]))["base"],
            )
            for dep in ancestors(nodes, key):
                if dep == "_base":
                    continue
                upstream = nodes[dep]
                try:
                    ws.publish(
                        root,
                        Path(upstream["path"]),
                        Path(upstream["archive"]),
                        snapshot=True,
                    )
                except ValueError as exc:
                    raise ValueError(f"集成冲突 {dep} · {exc}") from exc
            if key != "_join" and any(dep != "_base" for dep in n["deps"]):
                ws.git(root, "add", "-A")
                ws.git(
                    root,
                    "-c",
                    "user.name=Stagora",
                    "-c",
                    "user.email=local@stagora.invalid",
                    "commit",
                    "--allow-empty",
                    "-qm",
                    "Dependencies",
                )
                (root / ".git/stagora-base").write_text(
                    ws.oid(root, "rev-parse", "HEAD"), encoding="ascii"
                )
            if key != "_join":
                if n.get("carry"):
                    ws.publish(root,*map(Path,n["carry"]),snapshot=True)
                if q:
                    e["drivers"]=quality.drivers(root,q)
                text = run_member(s, card, g, key, model, root, dest, e)
                if q:
                    quality.protect(root,q,e)
                update["summary"] = ops.clean(text[:800])
                question = re.match(r"^ASK\s+([\w-]+)\s*[:：]\s*(.+)", text, re.S)
                if question and g.get("trial"):
                    raise ValueError("独立试验禁止跨方案咨询，须人工核对")
                if question and n.get("reply"):
                    raise ValueError("咨询方再次提问，转人工")
                if question:
                    to = question[1]
                    if (
                        nodes.get(to,{}).get("to")==key or to == key
                        or to not in nodes
                        or to.startswith("_")
                        or n["round"] >= 3
                    ):
                        to = "human"
                    update.update(
                        state="question",
                        reason=ops.clean(question[2][:800]),
                        to=to,
                        deadline=now() + 900,
                    )
                elif key == "_manager":
                    proposal = json.loads(
                        text.strip(chr(96)).removeprefix("json").strip()
                    )
                    validate(proposal)
                elif n["role"] in ("review", "workbuddy") and not n.get("reply"):
                    verdict = s.verdict_from_report(text)
                    if (
                        verdict["verdict"] != "pass"
                        or verdict.get("blocking") != 0
                        or verdict.get("human") is None
                        or verdict.get("suggest") is None
                    ):
                        raise ValueError("报告不通过或缺少明确结论：" + text[:300])
                    if verdict.get("human") != 0:
                        e["warning"] = "待人工确认，请查阅报告"
            meta = ws.record(root, dest, nid)
            e.update(version=meta["tree"][:12], changed=meta["files"][:100])
            violation=s.scope_report_note(slug,meta["files"])
            if violation:
                raise ValueError(violation+"。本轮改动保留，服务端交接报告需说明原因。")
            if (
                key == "_manager"
                or n.get("reply")
                or n.get("role") in ("review", "workbuddy")
            ) and meta["files"]:
                raise ValueError("咨询、经理和评审验收阶段不允许修改代码")
            if update["state"] == "passed" and (key == "_join" or n.get("checks")):
                rules = checks.catalog(s.DATA_DIR, slug)
                if key != "_join":
                    rules = [
                        dict(r, paths=[]) for r in rules if r["name"] in n["checks"]
                    ]
                    if len(rules) != len(set(n["checks"])):
                        raise ValueError("指定检查已改变")
                cfg = s.project_checks(slug)
                if q:
                    with s.wb_connect() as c:
                        meta["replay"]=quality.replay(c,slug,rid,key)
                        if key=="_join":
                            meta["replay"]=[name for m in quality.history(c,slug,rid) for name in m["checks"]]
                meta["baseline"]=base.get("baseline",{})
                if meta.get("replay"):
                    quality.reproduce(root,cfg,rules,meta,dest,nid,e)
                for stage in ("review", "verify"):
                    if q and key=="_join" and stage=="verify":
                        meta["replay"].extend(q.get("experiments",[]))
                    rows = checks.run_checks(root, stage, cfg, rules, meta, dest, nid)
                    if stage=="review":
                        rows=[r for r in e.get("reproduced",[]) if r["status"]!="pass"]+rows
                    e["rows"].extend(rows)
                    if q:
                        quality.seal_files(dest,e)
                    bad = [
                        r["name"]
                        for r in rows
                        if r["status"] in ("unavailable", "fail")
                        or (
                            key != "_join"
                            and r["name"] in n["checks"]
                            and r["status"] != "pass"
                        )
                    ]
                    if bad:
                        ws.verify(root,dest)
                        quality.check(s,slug,rid)
                        e["checkedFailure"]=True
                        raise ValueError("检查未通过：" + ", ".join(bad))
                    if key == "_join" and not any(
                        r["status"] == "pass"
                        and r["name"] != "Git 差异格式"
                        and (stage == "review" or checks.observed(r))
                        for r in rows
                    ):
                        raise ValueError("缺少联合验证实测：" + stage)
                    if stage == "verify":
                        if q and (key=="_join" or g.get("trial")):
                            quality.require_experiments(q,rows)
                        required = [
                            a for m in nodes.values() for a in m.get("accept", [])
                        ]
                        if q:
                            required+=q["required"]
                        required += checks.criteria(card["title"] + " " + card["body"])
                        e["coverage"] = {
                            a: checks.coverage(checks.criteria(a), rows)
                            or {"未编号": "待人工"}
                            for a in required
                        }
                        if any(
                            "待人工" in group.values()
                            for group in e["coverage"].values()
                        ):
                            if g.get("trial") or key == "_join" and cfg.get("strict"):
                                raise ValueError("严格模式下联合验证仍有未覆盖项")
                            e["warning"] = "部分验收项未覆盖，需逐项人工确认"
                ws.verify(root, dest)
        if q:
            quality.check(s,slug,rid)
        if not (dest / "result.md").exists():
            (dest / "result.md").write_text(n["task"] + "完成", encoding="utf8")
        if key != "_join":
            ws.seal(root, dest)
    except Exception as exc:
        if e.get("contract") and e.get("calls") and not (dest/"version.json").exists():
            try:
                meta=ws.record(root,dest,nid)
                e.update(version=meta["tree"],changed=meta["files"][:100])
            except (OSError,ValueError):
                e["warning"]="中断快照不完整，请人工核对"
        update = dict(
            state="failed", reason=ops.clean(str(exc) or type(exc).__name__)[:900]
        )
        proposal = None
    finally:
        e["log"] = jobs.status(nid)["log"]
        with s.FLOW_LOCK, s.wb_connect() as c:
            jobs.finish(nid)
            card, g = load(c, slug, rid)
            current = g["nodes"].get(key, {})
            if current.get("run") != nid or current.get("state") != "running":
                return
            current.update(update)
            if current.get("reply"):
                asker = g["nodes"][current["reply"]]
                if (
                    asker["run"] == current["question_run"]
                    and asker["state"] == "question"
                    and asker["to"] != "human"
                ):
                    if update["state"] == "passed" and now() <= asker["deadline"]:
                        asker.update(
                            state="waiting",
                            feedback="定向答复：" + update["summary"],
                            consult=False,
                        )
                    else:
                        asker["to"] = "human"
                current["state"] = "passed"
                current["reason"] = "咨询已结束 · " + update.get("reason", "")
            if proposal:
                g["proposal"] = proposal
            c.execute(
                "UPDATE flow_attempts SET decision=?,summary=?,error=?,ended_at=?,checks=? WHERE board_slug=? AND native_task_id=?",
                (
                    dict(passed="pass", failed="fail", question="question")[
                        update["state"]
                    ],
                    update.get("summary", ""),
                    update["reason"],
                    now(),
                    json.dumps(e, ensure_ascii=False),
                    slug,
                    nid,
                ),
            )
            if not g.get("trial") and e.get("contract") and e.get("checkedFailure"):
                try:
                    quality.graph_move(s,c,card,g,key,e["rows"])
                except (ValueError, OSError) as exc:
                    current["reason"]+=" · 决策暂停："+ops.clean(exc)[:300]
            store(
                c,
                card,
                g,
                f"{key} {nid} {update['state']} {update.get('to', '')} {update['reason']}",
            )
    if (update["state"]=="question" and update.get("to")!="human"
            and q.get("mode") in ("standard","high") and not g.get("paused")):
        with s.FLOW_LOCK,s.wb_connect() as c:
            latest,graph=load(c,slug,rid)
            asker=graph["nodes"][key]
            if (not latest["paused"] and asker.get("run")==nid and asker["state"]=="question"
                    and not asker.get("consult") and asker["to"]!="human"):
                action(s,slug,dict(op="consult",_automatic=True,card=rid,revision=latest["revision"],key=key))
    tick(s)


def view(s, slug, rid, space=False):
    with s.wb_connect() as c:
        stats = ops.report(c, slug)
        card, g = load(c, slug, rid) if rid else ({}, {})
        resources = ops.resources(c, slug)
        resources["shared"] = ops.resources(c, "*").get("shared", {})
        p = ops.policy(c, slug)
        runtime = (
            {m["role"]: m["ok"] for m in s.ai_team_status().get("members", [])}
            if "role_models" in s.load_ai_team_config()
            else {}
        )
        profiles = []
        for role in s.AI_TEAM_ROLES:
            profile = p.get("profiles", {}).get(role, {})
            a = stats["agents"].get(role, {})
            skills = profile.get("skills", "")
            score = (a.get("passed", 0) + 1) / (a.get("samples", 0) + 2) - a.get(
                "active", 0
            ) * 0.3
            score += sum(
                t in (card.get("title", "") + card.get("body", ""))
                for t in skills.split()
            )
            score -= a.get("rework", 0) / (1 + a.get("samples", 0))
            score -= min(0.25, a.get("seconds", 0) / (1 + a.get("samples", 0)) / 3600)
            available = (
                runtime.get(role, True)
                and profile.get("available", True)
                and a.get("active", 0) < profile.get("limit", 6)
            )
            profiles.append(
                dict(
                    role=role,
                    skills=skills,
                    available=available,
                    pool=s.role_model_options(role),
                    stats=a,
                    score=score if available else -100,
                )
            )
        result = dict(
            desk=portfolio.view(s,c,slug,card),
            catalog=checks.rule_view(checks.catalog(s.DATA_DIR, slug)),
            ok=True,
            resources=resources,
            stats=stats,
            outcomes=quality.metrics.outcomes(c,slug,stats),
            graph=g,
            revision=card.get("revision"),
            example=EXAMPLE,
            profiles=sorted(profiles, key=lambda r: -r["score"]),
        )
        if rid and space:
            result["space"] = spaces(c, card)
            wd = s.project_workdir(slug)
            if wd and Path(wd).is_dir():
                result["free"] = shutil.disk_usage(wd).free
        return result


def spaces(c, card, only=None):
    source = Path(card["source_dir"] or ".").resolve()
    out = []
    for row in c.execute(
        "SELECT archive,native_task_id,stage,decision FROM flow_attempts WHERE board_slug=? AND root_task_id=? AND archive!='' ORDER BY id DESC",
        (card["board_slug"], card["root_task_id"]),
    ):
        if only and row[1] != only:
            continue
        dest = Path(row[0])
        path = (
            source.parent / (source.name + ".stagora-" + row[1][6:])
            if row[2].startswith("node:")
            else Path(card["checkout"] or ".")
        )
        if (
            not (dest / "version.json").exists()
            or not path.is_dir()
            or path == Path(".")
        ):
            continue
        meta = ws.version(dest)
        size = sum(
            x.stat().st_size
            for x in path.rglob("*")
            if x.is_file() and not x.is_symlink()
        )
        reason = "保护活动任务、未合入修改或撤销依据"
        nodes = json.loads(card["graph"] or "{}").get("nodes", {})
        included = any(n.get("run") == row[1] for n in nodes.values())
        if (
            included
            and card["stage"] == "done"
            and card["publication"] == "applied"
            and row[2].startswith("node:")
            and row[2] != "node:_join"
            and row[3] == "pass"
            and str(path) != card["checkout"]
            and path.resolve() == path
            and path.parent == source.parent
            and not path.is_symlink()
            and re.fullmatch("local:[0-9a-f]{12}", row[1])
            and (dest / "owner.json").is_file()
        ):
            try:
                owner, stamp = json.loads(
                    (dest / "owner.json").read_text(encoding="utf8")
                )
                ws.check_base(path, dest)
                if owner == str(path) and stamp and ws.fingerprint(path) == stamp:
                    reason = ""
            except (ValueError, OSError):
                reason = "文件已改变"
        out.append(
            dict(
                path=str(path),
                bytes=size,
                free=shutil.disk_usage(path).free,
                version=meta["tree"][:12],
                reason=reason,
                run=row[1],
            )
        )
    return out


def cleanup(c, card, d):
    for entry in spaces(c, card, d.get("run")):
        if (
            not entry["reason"]
            and entry["run"] == d.get("run")
            and entry["path"] == d.get("confirm")
        ):
            root = Path(entry["path"])
            if (
                root.resolve() != root
                or root.parent != Path(card["source_dir"]).resolve().parent
            ):
                break
            shutil.rmtree(root, onerror=ws.unlink_readonly)
            c.execute(
                "INSERT INTO flow_events(board_slug,root_task_id,stage,kind,detail,created_at) VALUES(?,?,?,'clean',?,?)",
                (
                    card["board_slug"],
                    card["root_task_id"],
                    card["stage"],
                    entry["run"] + " 已清理 " + str(root),
                    now(),
                ),
            )
            return {"ok": True}
    raise ValueError("目录受保护或预览已失效")
