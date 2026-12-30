"""Admission and portfolio views for the existing flow engine."""

from pathlib import Path
import os, json, time, re, shutil
import assurance as a
import operations as ops
import card_workspace as ws


def member_busy(c, slug, role):
    # Project and global occupancy include both DAG workers and ordinary flows.
    active = c.execute(
        """SELECT DISTINCT a.board_slug,a.native_task_id FROM flow_attempts a JOIN flow_cards f USING(board_slug,root_task_id)
        WHERE ended_at IS NULL AND (a.stage LIKE 'node:%' OR (a.native_task_id=f.current_task_id AND f.stage_status='running'))
        AND coalesce(json_extract(nullif(a.dispatch,''),'$.role'),a.agent)=?""",
        (role,),
    ).fetchall()
    limits = [
        ops.policy(c, name).get("profiles", {}).get(role, {}).get("limit", 6)
        for name in {slug} | {r[0] for r in active}
    ]
    return len(active) >= min(limits)


def plan(s, c, slug, card):
    spec = a.derive(card)
    policy = ops.policy(c, slug)
    branch = bool(
        re.search(
            "跨端|联调|多分支|客户端.*服务端|服务端.*客户端", spec["source"], re.S
        )
    )
    if card.get("route") in ("manager", "flow"):
        branch = card["route"] == "manager"
    strategy = a.read(c, slug, "strategy", "current")
    mode = policy.get("quality", "off")
    if spec["risk"] == "高" and strategy.get("strengthen") and mode in ("off", "fast"):
        mode = "standard"
    roles = {}
    stats = ops.report(c, slug)["models"]
    for stage in s.STAGE_IDS:
        role = s.bound_role_for_stage(stage, slug)
        pool = s.role_model_options(role)
        if not s.AI_TEAM_SWITCHABLE.get(role):
            pool = pool[:1]
        if not pool:
            continue
        try:
            model = ops.select_model(
                c, slug, role, pool, rid=card.get("root_task_id", "")
            )
            why = (
                "项目锁定"
                if policy.get("locks", {}).get(role)
                else "历史通过率、负载与价格"
                if policy.get("auto")
                and min(stats.get(m, {}).get("samples", 0) for m in pool) >= 5
                else "项目默认或样本不足"
            )
            roles[stage] = dict(
                role=role,
                model=model,
                why=why,
                samples=stats.get(model, {}).get("samples", 0),
            )
        except ValueError as e:
            roles[stage] = dict(role=role, error=str(e))
    reserve = (
        policy.get("cards", {})
        .get(card.get("root_task_id"), {})
        .get("reserve", policy.get("project", {}).get("reserve"))
    )
    checks = s.project_checks(slug)["rules"]
    return dict(
        reserve=reserve * (1 if branch else 4) if reserve else "未知",
        coverage="未登记流程，请补驱动"
        if not any(r["stage"] == "verify" for r in checks)
        else "已登记，尚待实际执行",
        route="manager" if branch else "flow",
        quality=mode,
        risk=spec["risk"],
        roles=roles,
        checks=[r["name"] for r in s.project_checks(slug)["rules"]],
        questions=spec["questions"],
        calls="经理 1 次，批准后按节点追加" if branch else "预计 4 次，预审与返工另计",
        cost="未知",
        reason=("跨端改动，分支集成" if branch else "单流程")
        + ("，需持久化和异常复测" if spec["risk"] == "高" else "，沿用项目质量模式"),
        strategy=strategy.get("rev", 0),
    )


def jobs(c):
    return {
        r[0]: dict(
            json.loads(r[1]),
            slug=r[2],
            rid=r[0],
            stage=r[3],
            status=r[4],
            paused=r[5],
            revision=r[6],
            title=r[7],
        )
        for r in c.execute("""SELECT name,r.body,slug,stage,stage_status,paused,revision,f.title FROM resources r JOIN flow_cards f ON slug=board_slug AND name=root_task_id
        WHERE kind='queue' AND version=(SELECT max(version) FROM resources WHERE slug=r.slug AND name=r.name AND kind='queue')""")
    }


def batch(s, c, slug, d):
    rows = d["rows"]
    name = d["batch"].strip()
    if not name or not 1 <= len(rows) <= 100:
        raise ValueError("批次名必填，每批 1–100 张")
    if a.read(c, slug, "batch", name):
        raise ValueError("批次已登记")
    ids = {}
    for x in rows:
        if not x["title"].strip() or x["id"] in ids:
            raise ValueError("标题为空或编号重复")
        ids[x["id"]] = s.create_business_card(
            slug,
            x["title"],
            x.get("body", ""),
            x.get("module", "未分类"),
            "中",
            connection=c,
        )[0]
    a.write(c, slug, "batch", name, ids)
    known = jobs(c)
    for x in rows:
        rid = ids[x["id"]]
        deps = [ids.get(dep, dep) for dep in x.get("deps", [])]
        if not set(deps) <= set(known) | set(ids.values()):
            raise ValueError("前置卡不存在")
        card, _ = s.dag.load(c, slug, rid)
        proposal = plan(s, c, slug, dict(card, route=x.get("route")))
        if x.get("route") in ("manager", "flow"):
            proposal["route"] = x["route"]
        keys = [str(k).strip().casefold() for k in x.get("resources", [])]
        if any(not re.fullmatch(r"[\w:.-]{1,100}", k) for k in keys):
            raise ValueError("资源请填写端口或测试账号别名")
        a.write(
            c,
            slug,
            "queue",
            rid,
            dict(
                batch=name,
                deps=deps,
                keys=keys,
                priority=max(0, min(9, int(x.get("priority", 0)))),
                created=int(time.time()),
                state="排队" if d.get("authorized") is True else "暂停",
                plan=proposal,
                root=os.path.normcase(str(Path(s.project_workdir(slug)).resolve())),
            ),
        )


def cycle(alljobs, start):
    stack = [(start, set())]
    seen = set()
    while stack:
        key, path = stack.pop()
        if key in path:
            return True
        if key in seen:
            continue
        seen.add(key)
        stack.extend(
            (dep, path | {key}) for dep in alljobs.get(key, {}).get("deps", [])
        )
    return False


def conflict(x, y):
    return bool(
        set(x["keys"]) & set(y["keys"])
        or Path(x["root"]).is_relative_to(y["root"])
        or Path(y["root"]).is_relative_to(x["root"])
    )


def reason(s, c, alljobs, j):
    if j["state"] != "排队":
        return j["state"]
    if cycle(alljobs, j["rid"]):
        return "循环依赖 · 编辑前置"
    for dep in j["deps"]:
        if alljobs.get(dep, {}).get("stage") != "done":
            return "依赖等待 " + dep
    for other in alljobs.values():
        if (
            other["rid"] != j["rid"]
            and other["stage"] not in ("draft", "done")
            and conflict(j, other)
        ):
            return "路径或资源占用 " + other["rid"]
    slug = j["slug"]
    if not s.board_dir(slug).is_dir():
        return "项目未挂载"
    if os.path.normcase(str(Path(s.project_workdir(slug)).resolve())) != j["root"]:
        return "工程路径已变更"
    if not s.project_checks(slug)["isolate"]:
        return "请开启项目独立 Git"
    if (j["plan"]["questions"] or j["plan"]["risk"] == "高") and not a.read(
        c, slug, "spec", j["rid"]
    ):
        return "待决策 · 逐项验收"
    for role in {v["role"] for v in j["plan"]["roles"].values()}:
        p = ops.policy(c, slug).get("profiles", {}).get(role, {})
        count = c.execute(
            """SELECT count(*) FROM flow_attempts WHERE ended_at IS NULL AND
            coalesce(json_extract(nullif(dispatch,''),'$.role'),agent)=?""",
            (role,),
        ).fetchone()[0]
        if (
            not p.get("available", True)
            or count >= p.get("limit", 6)
            or member_busy(c, slug, role)
        ):
            return "成员等待 " + role
    try:
        root = Path(j["root"])
        copies = 6 if j["plan"]["route"] == "manager" else 1
        reserved = sum(
            x.get("space", 0)
            for x in alljobs.values()
            if x["stage"] not in ("draft", "done")
            and Path(x["root"]).drive == root.drive
        )
        size = ws.capacity(root, copies)
        j["space"] = size * copies
        if reserved + j["space"] + 64 * 1024**2 > shutil.disk_usage(root.parent).free:
            return "空间不足 · 其他项目已有副本预留"
        ops.guard(
            c, slug, j["rid"], j["plan"]["roles"].get("plan", {}).get("model", "")
        )
    except (ValueError, OSError) as e:
        return str(e)
    return ""


def admission(s, c, slug, card):
    rid = card["root_task_id"]
    spec = a.read(c, slug, "spec", rid)
    if spec:
        a.validate_config(s, slug, spec)
        if (
            card["stage"] == "draft"
            and ws.oid(Path(spec["root"]), "rev-parse", "HEAD") != spec["baseline"]
        ):
            raise ValueError("工程 HEAD 变化，请重新冻结验收")
    j = a.read(c, slug, "queue", rid)
    if not j:
        return
    alljobs = jobs(c)
    if j["plan"]["risk"] == "高" and not spec:
        raise ValueError("高风险任务请先冻结逐项验收")
    if card["stage"] == "draft":
        why = reason(s, c, alljobs, alljobs[rid])
        if why or "parents" not in j:
            raise ValueError(why or "等待调度器核对基线")
    elif j.get("parents") != [alljobs[dep]["revision"] for dep in j["deps"]]:
        raise ValueError("上游已重开或变更，请核对基线并从新卡重建")


def control(c, slug, d):
    rid = d["target"]
    j = a.read(c, slug, "queue", rid)
    row = c.execute(
        "SELECT stage FROM flow_cards WHERE board_slug=? AND root_task_id=?",
        (slug, rid),
    ).fetchone()
    if not j or j["rev"] != d["version"] or not row or row[0] != "draft":
        raise ValueError("已启动或版本变化，请从卡片暂停、停止或局部重试")
    deps = d.get("deps", j["deps"])
    if not set(deps) <= jobs(c).keys() or d["state"] not in ("排队", "暂停", "取消"):
        raise ValueError("前置或状态无效")
    j.update(state=d["state"], deps=deps, reason="")
    a.write(c, slug, "queue", rid, j)


def tick(s):
    with s.FLOW_LOCK, s.wb_connect() as c:
        alljobs = jobs(c)
        for rid, j in sorted(
            alljobs.items(),
            key=lambda pair: pair[1]["created"] - pair[1]["priority"] * 300,
        ):
            if j["stage"] != "draft" or j["state"] != "排队":
                continue
            slug = j["slug"]
            try:
                why = reason(s, c, alljobs, j)
                if not why:
                    entry = a.read(c, slug, "queue", rid)
                    entry.update(
                        space=j.get("space", 0),
                        parents=[alljobs[k]["revision"] for k in j["deps"]],
                        baseline=ws.oid(Path(j["root"]), "rev-parse", "HEAD"),
                        reason="",
                    )
                    a.write(c, slug, "queue", rid, entry)
                    c.commit()
                    if j["plan"]["route"] == "manager":
                        s.dag.action(
                            s,
                            slug,
                            dict(op="manager", revision=j["revision"], card=rid),
                        )
                    else:
                        s.start_flow(slug, rid)
                    j["stage"] = "plan"
            except Exception as exc:
                why = ops.clean(str(exc))[:300]
                if "parents" in a.read(c, slug, "queue", rid):
                    entry = a.read(c, slug, "queue", rid)
                    entry.update(state="暂停", reason=why)
                    a.write(c, slug, "queue", rid, entry)
                    c.commit()
                    continue
            if why and j.get("reason") != why:
                entry = a.read(c, slug, "queue", rid)
                entry.update(reason=why)
                a.write(c, slug, "queue", rid, entry)
                c.commit()


def dashboard(c):
    alljobs = jobs(c)
    result = []
    for row in c.execute(
        "SELECT board_slug,root_task_id,title,stage,stage_status,blocked_reason,round,paused,waiting_question FROM flow_cards ORDER BY updated_at DESC"
    ):
        slug, rid, title, stage, status, why, number, paused, question = row
        j = alljobs.get(rid, {})
        why = why or question or ""
        label = "执行中"
        if stage == "draft":
            why = j.get("reason") or j.get("state", "")
            label = (
                "待决策"
                if "决策" in why
                else "依赖等待"
                if "等待" in why
                else "待定"
                if not why or why == "排队"
                else "阻塞"
            )
        elif stage == "done":
            label = "已完成"
        elif paused:
            label = "暂停"
        elif stage == "human":
            label = "待验收"
            proof = a.read(c, slug, "proof", rid)
            spec = a.read(c, slug, "spec", rid)
            if spec:
                if proof.get("pending"):
                    why = "复测未完成，请核对后重试"
                elif proof.get("version", {}).get("spec") != spec["rev"]:
                    why = "验收条件已冻结，等待复测与补证"
                else:
                    facts = [
                        k + " " + v["reason"]
                        for k, v in proof.get("results", {}).items()
                        if v["status"] != "通过"
                    ]
                    if facts:
                        label = "阻塞"
                        why = "、".join(facts)
                    elif not a.read(c, slug, "sign", rid):
                        why = "等待核对原话及人工验收"
        elif status == "waiting_input":
            label = "待决策"
        elif status == "blocked":
            label = "阻塞"
        elif number > 1:
            label = "内部返工"
        result.append(
            dict(
                slug=slug,
                rid=rid,
                title=title,
                label=label,
                why=why,
                advice=a.diagnose(why) if why else "",
                job=j,
            )
        )
    return sorted(
        result, key=lambda x: (x["slug"], x["job"].get("batch", ""), x["label"])
    )


def replay(c, slug):
    groups = {}
    for j in jobs(c).values():
        if j["slug"] != slug:
            continue
        t = groups.setdefault(
            j["batch"], dict(cards=0, raised=0, reopened=0, returns=0)
        )
        t["cards"] += 1
        t["raised"] += j["plan"]["risk"] == "高" and j["plan"]["quality"] in (
            "off",
            "fast",
        )
        for event, n in c.execute(
            "SELECT kind,count(*) FROM flow_events WHERE board_slug=? AND root_task_id=? GROUP BY kind",
            (slug, j["rid"]),
        ):
            if event == "reopened":
                t["reopened"] += n
            if event == "first_return":
                t["returns"] += n
    for t in groups.values():
        t["suggestion"] = (
            "有退回或重开，建议对高风险任务加强复核"
            if t["raised"] and t["returns"] + t["reopened"]
            else "保留当前设置，继续积累同类样本"
        )
    return groups


def action(s, slug, d):
    rid = d.get("card", "")
    op = d["op"]
    if op == "vTest":
        return a.test(s, slug, d)
    with s.wb_connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if op == "vTime":
            card, _ = s.dag.load(c, slug, rid)
            if (
                card["revision"] != d["revision"]
                or type(d["minutes"]) != int
                or not 0 <= d["minutes"] <= 100000
            ):
                raise ValueError("请核对版本和累计人工分钟")
            a.write(c, slug, "effort", rid, dict(minutes=d["minutes"]))
            return dict(ok=True)
        if op == "vBatch":
            batch(s, c, slug, d)
        elif op == "vControl":
            control(c, slug, d)
        elif op == "vPreview":
            return dict(
                ok=True,
                plans=[
                    plan(
                        s,
                        c,
                        slug,
                        dict(
                            x, body=x.get("body", ""), module=x.get("module", "未分类")
                        ),
                    )
                    for x in d["rows"]
                ],
            )
        elif op == "vLesson":
            a.lesson(c, slug, d)
        elif op in ("vRelease", "vStrategy"):
            kind = "release" if op == "vRelease" else "strategy"
            if a.read(c, slug, kind, "current").get("rev", 0) != d["version"]:
                raise ValueError("项目设置已更新")
            if kind == "release":
                body = dict(value=d["value"].strip())
            else:
                body = dict(strengthen=d["strengthen"] is True, replay=replay(c, slug))
                if d.get("rollback"):
                    old = c.execute(
                        "SELECT body FROM resources WHERE slug=? AND kind='strategy' AND name='current' AND version=?",
                        (slug, d["rollback"]),
                    ).fetchone()
                    if not old:
                        raise ValueError("找不到历史策略")
                    body.update(
                        strengthen=json.loads(old[0])["strengthen"],
                        rollback=d["rollback"],
                    )
            a.write(c, slug, kind, "current", body)
        elif op == "vScan":
            release = a.read(c, slug, "release", "current").get("value")
            for key, x in ops.resources(c, slug).get("lesson", {}).items():
                item = x["body"]
                if item["status"] != "批准":
                    continue
                why = (
                    "规则过期"
                    if item["release"] != release or item["until"] <= time.time()
                    else "回归复测"
                    if item.get("mapping")
                    else ""
                )
                token = key + str(x["version"]) + why
                if why and not a.read(c, slug, "suggestion", token):
                    target = s.create_business_card(
                        slug,
                        why + " · " + key,
                        item["source"]
                        + "\n"
                        + item["text"]
                        + "\n"
                        + item.get("mapping", ""),
                        item["module"],
                        "中",
                        connection=c,
                    )[0]
                    a.write(c, slug, "suggestion", token, dict(card=target))
        else:
            card, g = s.dag.load(c, slug, rid)
            if card["revision"] != d["revision"] or (
                card["stage"] == "done" and op != "vDefect"
            ):
                raise ValueError("任务已变更或完成")
            if op == "vDefect":
                if not c.execute(
                    "SELECT 1 FROM flow_events WHERE board_slug=? AND root_task_id=? AND kind='first_accept'",
                    (slug, rid),
                ).fetchone():
                    raise ValueError("需有历史通过记录")
                run = d["run"]
                if (
                    not d["evidence"].strip()
                    or not c.execute(
                        "SELECT 1 FROM flow_attempts WHERE board_slug=? AND root_task_id=? AND native_task_id=? AND decision='pass'",
                        (slug, rid, run),
                    ).fetchone()
                ):
                    raise ValueError("需提供本卡已通过的执行编号及后验缺陷证据")
                a.write(
                    c,
                    slug,
                    "defect",
                    rid + "/" + run,
                    dict(run=run, evidence=ops.clean(d["evidence"])[:1000]),
                )
                return dict(ok=True)
            elif op == "vFreeze":
                a.freeze(s, c, slug, card, d)
            elif op == "vSign":
                a.sign(s, c, slug, card, d)
            elif op == "vInterface":
                a.interface(s, c, slug, card, g, d)
                return dict(ok=True)
            else:
                raise ValueError("操作无效")
            a.touch(c, slug, rid)
    return dict(ok=True)


def view(s, c, slug, card):
    result = dict(
        inbox=dashboard(c),
        replay=replay(c, slug),
        drivers=a.catalog(s, slug),
        strategyHistory=[
            json.loads(r[0])
            for r in c.execute(
                "SELECT body FROM resources WHERE slug=? AND kind='strategy' ORDER BY version DESC",
                (slug,),
            )
        ],
    )
    if card:
        rid = card["root_task_id"]
        result.update(
            trace=[
                dict(
                    run=r[0],
                    stage=r[1],
                    archive=r[2],
                    decision=r[3],
                    summary=r[4],
                    references=json.loads(r[5] or "{}").get("references", []),
                    coverage=json.loads(r[5] or "{}").get("coverage", {}),
                )
                for r in c.execute(
                    "SELECT native_task_id,stage,archive,decision,summary,checks FROM flow_attempts WHERE board_slug=? AND root_task_id=? ORDER BY id DESC",
                    (slug, rid),
                )
            ],
            draft=a.derive(card),
            matrix=a.matrix(s, c, slug, card),
            proposal=plan(s, c, slug, card),
            citations=a.citations(c, slug, card["module"]),
            candidates=a.candidates(s, c, slug, card),
            history=[
                dict(kind=k, version=v, created=t, body=json.loads(b))
                for k, v, t, b in c.execute(
                    "SELECT kind,version,created,body FROM resources WHERE slug=? AND name=? AND kind IN ('spec','proof','interface','sign') ORDER BY rowid DESC",
                    (slug, rid),
                )
            ],
        )
    return result


def auto_tests(s):
    with s.wb_connect() as c:
        pairs = c.execute("""SELECT board_slug,root_task_id FROM flow_cards WHERE stage='human' AND paused=0 AND EXISTS
            (SELECT 1 FROM resources WHERE slug=board_slug AND name=root_task_id AND kind='spec')""").fetchall()
    for slug, rid in pairs:
        with s.FLOW_LOCK, s.wb_connect() as c:
            card, g = s.dag.load(c, slug, rid)
            spec = a.read(c, slug, "spec", rid)
            if not spec.get("auto") or not any(x.get("mapping") for x in spec["items"]):
                continue
            m = a.matrix(s, c, slug, card)
            if (
                m.get("error")
                or a.read(c, slug, "proof", rid).get("version") == m["version"]
            ):
                continue
            previous = c.execute(
                "SELECT coalesce(max(id),0) FROM flow_events"
            ).fetchone()[0]
            a.test(s, slug, dict(card=rid, revision=card["revision"]))
            live, _ = s.dag.load(c, slug, rid)
            results = a.matrix(s, c, slug, live)["results"]
            failed = [
                dict(
                    name=k,
                    status="fail",
                    signature=r.get("case"),
                    detail="预期 " + str(r["expected"]) + " 实际 " + str(r["actual"]),
                    covers=[k],
                )
                for k, r in results.items()
                if r["status"] == "失败"
            ]
            if (
                failed
                and s.quality.get(c, slug, rid)
                and all(r["status"] in ("失败", "通过") for r in results.values())
            ):
                # Use the original writer, permissions, rounds and takeover limits.
                if g:
                    if not g.get("trial"):
                        s.quality.graph_move(s, c, live, g, "_join", failed)
                        if g["nodes"]["_join"]["state"] == "waiting":
                            s.dag.store(c, live, g, "自动复测失败，局部修复")
                            internal_return(c, slug, rid, previous)
                else:
                    s.direct_repair(live, failed)
                    internal_return(c, slug, rid, previous)


def internal_return(c, slug, rid, previous):
    # Human acceptance metrics must exclude automatic rework.
    c.execute(
        """UPDATE flow_events SET kind='internal_return' WHERE id=(
        SELECT max(id) FROM flow_events WHERE board_slug=? AND root_task_id=? AND kind='first_return')
        AND id>? AND EXISTS(SELECT 1 FROM flow_cards WHERE board_slug=? AND root_task_id=? AND stage='impl')""",
        (slug, rid, previous, slug, rid),
    )
