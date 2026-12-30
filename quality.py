"""Frozen acceptance contracts and bounded, evidence-driven repairs."""

import hashlib
import json
import tempfile
from pathlib import Path
import re
import time
import uuid

import card_workspace as ws
import managed_process as jobs
import operations as ops
import quality_metrics as metrics
import validation as v


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def get(c, slug, rid):
    row = c.execute(
        "SELECT body FROM quality_contract WHERE slug=? AND rid=?", (slug, rid)
    ).fetchone()
    return json.loads(row[0]) if row else {}


def save(c, slug, rid, contract):
    c.execute(
        "INSERT OR REPLACE INTO quality_contract VALUES(?,?,?)",
        (slug, rid, json.dumps(contract)),
    )


def configuration(s, slug):
    policy = s.load_flow_policy()
    rules = v.catalog(s.DATA_DIR, slug)
    return dict(
        drivers=drivers(Path(s.project_workdir(slug)), {"config": {"rules": rules}}),
        scope=s.project_scope(slug),
        rules=rules,
        settings=s.project_checks(slug),
        gates={k: policy.get(k) for k in ("review_mode", "verify_mode")},
    )


def freeze(s, c, card, plan):
    slug, rid = card["board_slug"], card["root_task_id"]
    import assurance
    mode = ops.policy(c, slug).get("quality", "off")
    requested = assurance.read(c, slug, "queue", rid).get("plan",{}).get("quality")
    if requested=="standard" and mode in ("fast","off"):
        mode="standard"
    if mode == "off" or get(c, slug, rid):
        return
    config = configuration(s, slug)
    if (
        mode in ("standard", "high")
        and config["gates"]["verify_mode"] == "skip"
        and not plan.get("nodes")
    ):
        raise ValueError("标准和高质量模式需要启用功能验收")
    request = card["title"] + "\n" + (card["body"] or "")
    items = [a for n in plan.get("nodes", []) for a in n.get("accept", [])]
    save(
        c,
        slug,
        rid,
        dict(
            mode=mode,
            request=request,
            config=config,
            version=digest(config),
            plan=digest(plan),
            items=items,
            required=v.criteria(request + "\n" + "\n".join(items)),
        ),
    )


def check(s, slug, rid):
    with s.wb_connect() as c:
        q = get(c, slug, rid)
    if q and digest(configuration(s, slug)) != q["version"]:
        raise ValueError(
            "检查版本或范围变化，旧证据失效。恢复启动配置后重试，或新开卡重新验证"
        )
    return q


def history(c, slug, rid):
    return [
        json.loads(x[0])
        for x in c.execute(
            "SELECT body FROM quality_moves WHERE slug=? AND rid=? ORDER BY rowid",
            (slug, rid),
        )
    ]


def record(c, slug, rid, move):
    c.execute(
        "INSERT INTO quality_moves VALUES(?,?,?,?)",
        (slug, rid, move["run"], json.dumps(move)),
    )
    c.execute(
        "INSERT INTO flow_events(board_slug,root_task_id,stage,kind,detail,created_at) VALUES(?,?,?,?,?,?)",
        (
            slug,
            rid,
            move["owner"],
            "quality",
            move["reason"] + " · " + move["target"],
            int(time.time()),
        ),
    )


def identity(p, model):
    name = p.get("aliases", {}).get(model, model)
    return re.sub(r"[-_. ]", "", name.split("/")[-1].lower().removesuffix(":latest"))


def candidates(s, p, role, model, pinned):
    if pinned or p.get("locks", {}).get(role):
        return []
    result = []
    for writer in p.get("writers", []):
        if writer != "docs":  # Reasonix has no verified ephemeral diagnostic mode.
            continue
        if p.get("profiles", {}).get(writer, {}).get("available") is False:
            continue
        pool = s.role_model_options(writer)
        for m in pool[:1] if writer == "code" else pool:
            if (
                m
                and p.get("locks", {}).get(writer, m) == m
                and identity(p, m) != identity(p, model)
            ):
                result.append([writer, m])
    return result


def decide(s, c, card, owner, run, rows, actor, number, pinned=False, manual=False):
    slug, rid = card["board_slug"], card["root_task_id"]
    q, p = get(c, slug, rid), ops.policy(c, slug)
    policy = s.load_flow_policy()
    moves = history(c, slug, rid)
    prior = [m for m in moves if m["owner"] == owner and m["action"] != "stop"]
    failed = [r for r in rows if r["status"] == "fail"]
    faults = [
        digest([q["version"], r["name"], r.get("covers"), r.get("signature")])
        for r in failed
    ]
    role, model = actor
    pool = candidates(s, p, role, model, pinned)
    if len(pool) > 1 and p.get("auto"):
        pool = metrics.rank(
            pool, metrics.outcomes(c, slug)["pairs"], card["module"], model
        )
    limit = int(policy.get("max_rounds") or 3)
    cap = policy.get("max_auto_returns", 2)
    remaining = min(
        limit - number,
        cap - sum(m["action"] != "stop" for m in moves) if cap else limit,
    )
    move = dict(
        manual=manual,
        owner=owner,
        run=run,
        faults=faults,
        actor=actor,
        target=model,
        role=role,
        checks=[r["name"] for r in failed],
        candidates=pool,
        remaining=max(0, remaining),
        detail=ops.clean(
            "\n".join(r["name"] + " " + r.get("detail", "") for r in failed)
        )[:1800],
    )

    def finish(action, reason):
        return dict(move, action=action, reason=reason)

    limits = [p.get("project", {}), p.get("cards", {}).get(rid, {})]
    if any(limits):
        stats = ops.report(c, slug)
        move["budgets"] = []
        for scope, b, t in zip(
            ("项目", "卡片"), limits, (stats["total"], stats["cards"].get(rid, {}))
        ):
            remaining_budget = dict(scope=scope)
            if "calls" in b:
                remaining_budget["calls"] = max(0, b["calls"] - t.get("calls", 0))
            if "tokens" in b:
                remaining_budget["tokens"] = (None if t.get("unreported") or t.get("token_unknown")
                    else max(0, b["tokens"] - t.get("tokens", 0) - b["token_reserve"] * t.get("token_pending", 0)))
            if "cost" in b:
                remaining_budget["cost"] = max(
                    0, b["cost"] - t.get("cost", 0) - b["reserve"] * t.get("pending", 0)
                )
            move["budgets"].append(remaining_budget)
    if not manual:
        if (
            card["paused"]
            or q.get("hold")
            or not policy.get("auto_return_on_reject", True)
        ):
            return finish("stop", "自动修复已暂停，核对证据后手动重试")
        if any(
            r.get("origin") == "缺少基线"
            and any(
                rule.get("baseline") and rule["name"] == r["name"]
                for rule in q["config"]["rules"]
            )
            for r in failed
        ):
            return finish("stop", "基线不可用，请先核对测试环境")
        if role not in ("code",) and not any(m["action"] == "takeover" for m in prior):
            return finish("stop", "实施者未获自动写入能力，请手动核对")
        if not owner or not faults or any(r["status"] == "unavailable" for r in rows):
            return finish("stop", "环境、证据或责任不明确，先补充诊断")
        if any(r.get("origin") == "历史失败" for r in failed):
            return finish("stop", "历史失败，先核对基线")
        if any(
            not r.get("detail", "").strip()
            or re.search(
                r"(?i)ModuleNotFoundError|FileNotFoundError|SyntaxError: unexpected character after line continuation character|connection refused|missing driver|服务端未就绪|外部依赖",
                r["detail"],
            )
            for r in failed
        ):
            return finish("stop", "缺少可靠复现或外部依赖未就绪，请补充诊断")
        if not card["graph"] and not card["checkout"]:
            return finish("stop", "原地模式不能自动撤销，请核对修改后手动接管")
        if prior and prior[-1]["action"] == "takeover":
            return finish("stop", "接管后仍有失败，核对补丁和回归记录后人工处理")
    if remaining <= 0:
        return finish("stop", "已达累计轮次或自动退回上限，请人工核查")
    repeated = (
        prior
        and prior[-1]["actor"] == list(actor)
        and set(faults).intersection(prior[-1]["faults"])
    )
    if manual or repeated:
        if not pool:
            return finish("stop", "无不同底层模型的可写候选或模型已锁定")
        move["role"], move["target"] = pool[0]
    try:
        ops.guard(
            c, slug, rid, move["target"], count=2 if repeated and not manual else 1
        )
    except ValueError as exc:
        return finish("stop", str(exc))
    move["remaining"] -= 1
    if manual or repeated:
        return finish(
            "takeover",
            "人工指定独立诊断"
            if manual
            else "定向修复后同一故障仍复现，独立诊断并接管",
        )
    return finish("repair", "新增或变化的失败，先定向修复")


def ensure_live(s, c, slug, rid, nid):
    card, g = s.dag.load(c, slug, rid)
    if card["paused"] or not (
        card["current_task_id"] == nid
        and card["stage_status"] == "running"
        or any(
            n.get("run") == nid and n["state"] == "running"
            for n in g.get("nodes", {}).values()
        )
    ):
        raise ValueError("任务已暂停或本轮已失效")


def auxiliary(s, slug, rid, nid, root, dest, role, model, prompt, kind, move=None):
    """Charge an independent read-only call under the owning process cancellation key."""
    uid = "local:" + uuid.uuid4().hex[:12]
    folder = dest.parent / uid[6:]
    folder.mkdir()
    brief, out = folder / "brief.md", root / (".stagora-" + uid[6:] + ".md")
    if out.exists() or out.is_symlink():
        raise ValueError("诊断路径冲突")
    brief.write_text(prompt, encoding="utf8")
    spec = dict(
        role=role,
        anchor=str(root),
        brief=str(brief),
        out=str(out),
        model=model,
        checkout="",
        sandbox="read-only",
        timeout=int(s.load_ai_team_config().get("timeout") or 1800),
    )
    e = dict(rows=[], role=role, calls=1, input_chars=len(prompt), parent=nid)
    with s.FLOW_LOCK, s.wb_connect() as c:
        c.execute("BEGIN IMMEDIATE")
        ensure_live(s, c, slug, rid, nid)
        p = ops.policy(c, slug)
        validate_writer(s, c, slug, rid, move)
        pool = s.role_model_options(role)
        ops.select_model(c, slug, role, pool[:1] if role == "review" else pool, model)
        limit = p.get("profiles", {}).get(role, {}).get("limit", 8)
        active = c.execute(
            """SELECT count(*) FROM flow_attempts a JOIN flow_cards f USING(board_slug,root_task_id)
            WHERE board_slug=? AND ended_at IS NULL AND native_task_id<>?
            AND (stage_status='running' AND current_task_id=native_task_id OR a.stage LIKE 'node:%' OR a.stage IN ('diagnosis','preflight'))
            AND coalesce(json_extract(nullif(a.dispatch,''),'$.role'),a.agent)=?""",
            (slug, nid, role),
        ).fetchone()[0]
        if active >= limit:
            raise ValueError("辅助成员并发已满，请稍后重试")
        ops.guard(c, slug, rid, model)
        limits = ops.runner_limits(c, slug, rid, e, retry=True)
        c.execute(
            """INSERT INTO flow_attempts(board_slug,root_task_id,stage,round,native_task_id,
                     agent,model,created_at,archive,checks) VALUES(?,?,?,0,?,?,?,?,?,?)""",
            (
                slug,
                rid,
                kind,
                uid,
                role,
                model,
                int(time.time()),
                str(folder),
                json.dumps(e),
            ),
        )
    error, result = "", ""
    try:
        p = jobs.run(
            nid,
            kind,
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
        runtime(e, info, model)
        if kind == "diagnosis" and not info.get("fresh"):
            raise ValueError("CLI 未确认新会话，停止自动写入")
        if p.returncode or not info.get("ok") or not out.is_file() or out.is_symlink():
            raise ValueError(info.get("error") or "独立调用失败")
        result = ops.clean(out.read_text(encoding="utf8")).strip()
        out.unlink()
        (folder / "result.md").write_text(result, encoding="utf8")
        if not result:
            raise ValueError("独立意见为空")
        e["output_chars"] = len(result)
        return result
    except Exception as exc:
        error = ops.clean(str(exc))[:500] or "执行失败"
        raise
    finally:
        with s.wb_connect() as c:
            c.execute(
                """UPDATE flow_attempts SET checks=?,decision=?,error=?,summary=?,ended_at=?
                         WHERE board_slug=? AND native_task_id=? AND ended_at IS NULL""",
                (
                    json.dumps(e),
                    "fail" if error else "pass",
                    error,
                    result[:600],
                    int(time.time()),
                    slug,
                    uid,
                ),
            )


def runtime(e, info, model):
    e.update(
        cli=info.get("cli", "未上报"),
        actual=info.get("model", "未上报"),
        session="临时会话" if info.get("fresh") else "CLI 未确认会话隔离",
    )
    if info.get("model") and info["model"] != model:
        raise ValueError("执行模型与配置不一致")


def diagnose(s, slug, rid, nid, root, dest, move, q):
    rules = [r for r in q["config"]["rules"] if r["name"] in move["checks"]]
    prompt = "\n".join(
        [
            "独立诊断，只读。返回两行，分别以 假设： 和 实验： 开头，说明可区分原因的实验。",
            q["request"],
            str(q["config"]["scope"]),
            str(q["required"]),
            ops.clean(json.dumps(rules, ensure_ascii=False)),
            move["detail"],
        ]
    )
    precheck(s, root, nid, move["role"], move["target"])
    before = ws.tree(root) if (root / ".git/stagora-base").exists() else None
    # Codex exec --ephemeral is the supported fresh diagnostic channel.
    if move["role"] != "docs":
        raise ValueError("接管成员无法确认只读新会话，请人工核对")
    # Export only the current index, without the previous reports, Git history or ignored files.
    if before:
        with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
            ws.git(
                root,
                "checkout-index",
                "--all",
                "--prefix=" + Path(tmp).as_posix() + "/",
            )
            result = auxiliary(
                s,
                slug,
                rid,
                nid,
                Path(tmp),
                dest,
                "docs",
                move["target"],
                prompt,
                "diagnosis",
                move,
            )
    else:
        result = auxiliary(
            s,
            slug,
            rid,
            nid,
            root,
            dest,
            "docs",
            move["target"],
            prompt,
            "diagnosis",
            move,
        )
    if before and ws.tree(root) != before:
        raise ValueError("诊断修改了工程，停止接管")
    if not all(
        re.search(r"(?m)^\s*" + k + r"[ \t]*[:：][ \t]*\S", result)
        for k in ("假设", "实验")
    ):
        raise ValueError("缺少独立假设或可区分实验，请核对诊断报告")
    return "\n独立诊断记录：\n" + result[:3000] + "\n先复现再修复，禁止削弱检查。\n"


def replay(c, slug, rid, owner):
    return list(
        dict.fromkeys(
            k for m in history(c, slug, rid) if m["owner"] == owner for k in m["checks"]
        )
    )


def validate_writer(s, c, slug, rid, move):
    if not move:
        return
    p = ops.policy(c, slug)
    if get(c, slug, rid).get("hold") and not move.get("manual"):
        raise ValueError("自动接管已暂停")
    if move["action"] in ("takeover", "continue") and [
        move["role"],
        move["target"],
    ] not in candidates(s, p, *move["actor"], False):
        raise ValueError("接管授权或模型锁定已变化")
    pool = s.role_model_options(move["role"])
    ops.select_model(
        c,
        slug,
        move["role"],
        pool[:1] if move["role"] == "code" else pool,
        move["target"],
    )


def graph_move(s, c, card, g, key, rows, manual=False):
    nodes = g["nodes"]
    slug, rid = card["board_slug"], card["root_task_id"]
    owner = key
    if (
        key == "_join"
        or nodes[key].get("role") != "code"
        and not nodes[key].get("move")
    ):
        names = {r["name"] for r in rows if r["status"] == "fail"}
        ids = {a for r in rows if r["status"] == "fail" for a in r.get("covers", [])}
        matches = [
            k
            for k, n in nodes.items()
            if (n.get("role") == "code" or n.get("move"))
            and (
                names.intersection(n.get("checks", []))
                or ids.intersection(v.criteria(" ".join(n.get("accept", []))))
            )
        ]
        owner = matches[0] if len(matches) == 1 else ""
    n = nodes.get(owner, {})
    actor = [n.get("role", ""), n.get("executed", "")]
    move = decide(
        s,
        c,
        card,
        owner,
        "manual:" + uuid.uuid4().hex if manual else nodes[key]["run"],
        rows,
        actor,
        n.get("round", 1),
        bool(n.get("model") and not n.get("move")),
        manual,
    )
    if (
        not owner
        or not actor[1]
        or any(
            m["state"] == "running"
            and (k == owner or owner in s.dag.ancestors(nodes, k))
            for k, m in nodes.items()
        )
    ):
        move.update(action="stop", reason="集成失败责任不明或下游执行中，需补充诊断")
    if manual and move["action"] == "takeover" and not rows:
        if (
            jobs.status(n.get("run"))["pid"]
            or not (Path(n["archive"]) / "version.json").exists()
        ):
            raise ValueError("无法确认分支退出或缺少残留补丁，请人工核对后重跑")
        move.update(
            action="continue",
            reason="人工确认中断，保留分支补丁",
            detail=n.get("reason", ""),
        )
    if manual and move["action"] == "stop":
        raise ValueError(move["reason"])
    record(c, slug, rid, move)
    if move["action"] == "stop":
        nodes[key]["reason"] += " · " + move["reason"]
        return
    for k, m in nodes.items():
        if not m.get("reply") and (k == owner or owner in s.dag.ancestors(nodes, k)):
            m.update(state="waiting", reason="")
            if k != owner:
                m.pop("carry", None)
    n.update(
        move=move,
        role=move["role"],
        model=move["target"],
        feedback=move["detail"],
        carry=[n["path"], n["archive"]],
    )


def drivers(root, q):
    result = {}
    for rule in q["config"]["rules"]:
        for arg in rule.get("argv", []):
            if len(arg) > 240 or "\n" in arg or "{" in arg or arg.startswith("-"):
                continue
            path = root / arg
            if path.is_file():
                with path.open("rb") as f:
                    result[arg] = hashlib.file_digest(f, "sha256").hexdigest()
    return result


def protect(root, q, e):
    current = drivers(root, q)
    if any(current.get(k) != val for k, val in e["drivers"].items()):
        raise ValueError("测试驱动文件发生变化，请核对验收标准")


def reproduce(root, cfg, rules, delta, dest, nid, e):
    subset = [r for r in rules if r["name"] in delta["replay"]]
    folder = dest / "replay"
    folder.mkdir()
    rows = e["reproduced"] = []
    for stage in ("review", "verify"):
        rows.extend(
            v.run_checks(
                root,
                stage,
                dict(cfg, git=cfg["git"] and "Git 差异格式" in delta["replay"]),
                subset,
                delta,
                folder,
                nid,
            )
        )
    for i, r in enumerate(rows):
        if r.get("log"):
            name = f"check-{30000 + i}.log"
            (folder / r["log"]).replace(dest / name)
            r["log"] = name
        r["proof"] = ["replay/" + p for p in r.get("proof", [])]


def precheck(s, root, nid, role, model):
    spec = dict(
        anchor=str(root),
        role=role,
        checkout="",
        model=model,
        brief=str(root / "brief.md"),
        out=str(root / "probe.md"),
        timeout=30,
        sandbox="read-only",
    )
    if not root.is_dir():
        raise ValueError("工程目录不可用")
    with tempfile.NamedTemporaryFile(dir=root):
        pass
    p = jobs.run(
        nid,
        "核对接管 CLI",
        s.execution_args(spec) + ["--check"],
        60,
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf8",
        errors="replace",
    )
    info = json.loads(p.stdout.strip().splitlines()[-1]) if p.stdout.strip() else {}
    if p.returncode or not info.get("ok") or info.get("model") != model:
        raise ValueError(info.get("error") or "接管 CLI 或模型不可用")


def verify_files(s, slug, rid):
    q = check(s, slug, rid)
    if not q:
        return
    with s.wb_connect() as c:
        card, g = s.dag.load(c, slug, rid)
        latest = {
            a["stage"]: a
            for a in c.execute(
                """SELECT stage,archive,checks,round FROM flow_attempts
                WHERE board_slug=? AND root_task_id=? AND decision='pass' ORDER BY id""",
                (slug, rid),
            )
        }
    for stage in ["node:_join"] if g else ["review", "verify"]:
        a = latest.get(stage)
        if not a:
            if stage == "verify" and not q.get("experiments"):
                continue
            raise ValueError("缺少验收轮次：" + stage)
        e = json.loads(a["checks"])
        if e.get("contract") != q["version"]:
            raise ValueError("验收版本失效")
        for name, expected in e.get("filesHash", {}).items():
            path = Path(a["archive"]) / name
            if (
                not path.is_file()
                or path.is_symlink()
                or hashlib.sha256(path.read_bytes()).hexdigest() != expected
            ):
                raise ValueError("验收证据缺失或已变化：" + name)


def seal_files(dest, e):
    e["filesHash"] = {
        name: hashlib.sha256((dest / name).read_bytes()).hexdigest()
        for r in e.get("rows", [])
        for name in [r.get("log"), *r.get("proof", [])]
        if name
    }


def preflight(s, slug, rid, nid, root, dest, primary, plan):
    """Only activate existing trusted checks. Never execute AI-provided commands."""
    with s.wb_connect() as c:
        q = get(c, slug, rid)
        if q.get("mode") not in ("standard", "high") or q.get("opinions"):
            return
        p = ops.policy(c, slug)
        options = []
        seen = set() if q["mode"] == "high" else {identity(p, primary)}
        for role in ("docs", "review"):
            if p.get("profiles", {}).get(role, {}).get("available") is False:
                continue
            pool = s.role_model_options(role)
            for model in pool if role == "docs" else pool[:1]:
                if (
                    model
                    and p.get("locks", {}).get(role, model) == model
                    and identity(p, model) not in seen
                ):
                    options.append((role, model))
                    seen.add(identity(p, model))
    count = 2 if q["mode"] == "high" else 1
    if len(options) < count:
        raise ValueError("缺少不同模型的独立核对成员，请核对候选与锁定配置")
    available = {
        r["name"]: r.get("covers", [])
        for r in q["config"]["rules"]
        if r["stage"] == "verify"
    }
    prompt = "\n".join(
        [
            "实施前独立核对。只读，从原话推导方案与风险，检查跨天、断线等遗漏。仅返回 JSON。",
            '{"plan":"方案和风险","cases":[{"id":"AC04","step":"场景及可观察预期","check":"已登记流程名"}]}',
            "没有补充则 cases 为空数组，禁止生成命令。",
            q["request"],
            str(q["config"]["scope"]),
            str(available),
        ]
    )
    if count == 1:
        prompt += "\n核对下列方案的遗漏：\n" + plan[:6000]
    opinions = []
    cases = {}
    disputes = set()
    for role, model in options[:count]:
        if (root / ".git/stagora-base").exists():
            with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
                ws.tree(root)
                ws.git(
                    root,
                    "checkout-index",
                    "--all",
                    "--prefix=" + Path(tmp).as_posix() + "/",
                )
                result = auxiliary(
                    s, slug, rid, nid, Path(tmp), dest, role, model, prompt, "preflight"
                )
        else:
            result = auxiliary(
                s, slug, rid, nid, root, dest, role, model, prompt, "preflight"
            )
        opinion = json.loads(result.strip(chr(96)).removeprefix("json").strip())
        if not isinstance(opinion.get("plan"), str) or not isinstance(
            opinion.get("cases"), list
        ):
            raise ValueError("独立核对报告不完整")
        opinions.append(dict(model=model, plan=opinion["plan"][:1600]))
        for case in opinion["cases"]:
            ac, name, step = case["id"].upper(), case["check"], case["step"]
            if (
                not re.fullmatch(r"AC[-_]?\d+", ac)
                or not isinstance(step, str)
                or not step.strip()
            ):
                raise ValueError("独立验收项格式不完整")
            if name not in available or ac not in available[name]:
                raise ValueError(
                    "缺少可信实验，请登记检查后重新建卡：" + ac + " " + step[:200]
                )
            if any(
                ac == old and (name != old_name or step[:400] != old_step)
                for old, old_name, old_step in cases
            ):
                disputes.add(ac)
            cases[(ac, name, step[:400])] = True
    if disputes:
        role, model = next(((r, m) for r, m in options if r == "docs"), options[0])
        arbitration = (
            "争议复核，只读。按原话归纳区分假设的实验，禁止删除验收项、测试或更改通过门槛。\n"
            + q["request"]
            + "\n"
            + str(list(cases))
        )
        summary = auxiliary(
            s, slug, rid, nid, root, dest, role, model, arbitration, "preflight"
        )
        opinions.append(dict(model=model, plan="争议实验：" + summary[:1600]))
    with s.FLOW_LOCK, s.wb_connect() as c:
        c.execute("BEGIN IMMEDIATE")
        ensure_live(s, c, slug, rid, nid)
        q = get(c, slug, rid)
        q.update(
            opinions=opinions,
            disputes=sorted(disputes),
            experiments=sorted({name for _, name, _ in cases}),
            required=sorted(set(q["required"]) | {ac for ac, _, _ in cases}),
        )
        q["items"].extend(f"{ac} {step} · 实验 {name}" for ac, name, step in cases)
        save(c, slug, rid, q)


def require_experiments(q, rows):
    missing = set(q.get("experiments", [])) - {r["name"] for r in rows if v.observed(r)}
    if missing:
        raise ValueError(
            "独立核对要求的实验没有有效结果：" + ", ".join(sorted(missing))
        )


def trial_plan(s, c, card):
    slug, rid = card["board_slug"], card["root_task_id"]
    p = ops.policy(c, slug)
    if (
        p.get("quality") != "high"
        or "docs" not in p.get("writers", [])
        or p.get("parallel", 2) < 2
    ):
        raise ValueError("独立试验要求高质量模式、Codex 写入授权与至少两个并发名额")
    rules = v.catalog(s.DATA_DIR, slug)
    if {r["stage"] for r in rules} != {"review", "verify"}:
        raise ValueError("请先登记工程与流程检查")
    required = v.criteria(card["title"] + " " + card["body"])
    if not required:
        raise ValueError("高价值试验须给出原话中的验收编号")
    nodes = []
    for role in ("code", "docs"):
        pool = s.role_model_options(role)
        if nodes:
            pool = [m for m in pool if identity(p, m) != identity(p, nodes[0]["model"])]
        if not pool:
            raise ValueError("需要两个不同底层模型")
        model = ops.select_model(c, slug, role, pool[:1] if role == "code" else pool)
        ops.guard(c, slug, rid, model, count=4)
        nodes.append(
            dict(
                id="trial_" + role,
                role=role,
                model=model,
                deps=[],
                task="从冻结基线独立实现完整需求，不读其他方案",
                deliverable="完整实现与复测说明",
                accept=required,
                checks=[r["name"] for r in rules],
            )
        )
    if identity(p, nodes[0]["model"]) == identity(p, nodes[1]["model"]):
        raise ValueError("需要两个不同底层模型")
    return dict(nodes=nodes)
