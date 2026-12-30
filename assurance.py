"""Opt-in acceptance ledger stored in existing versioned resources."""

import json, re, time
from pathlib import Path
import card_workspace as ws
import flow_driver as driver
import operations as ops
import quality
import validation


def read(c, slug, kind, key):
    row = c.execute(
        "SELECT version,body FROM resources WHERE slug=? AND kind=? AND name=? ORDER BY version DESC LIMIT 1",
        (slug, kind, key),
    ).fetchone()
    return dict(json.loads(row[1]), rev=row[0]) if row else {}


def write(c, slug, kind, key, body):
    version = read(c, slug, kind, key).get("rev", 0) + 1
    c.execute(
        "INSERT INTO resources VALUES(?,?,?,?,?,?)",
        (
            slug,
            kind,
            key,
            version,
            json.dumps(dict(body, rev=version), ensure_ascii=False),
            int(time.time()),
        ),
    )
    return version


def derive(card):
    source = card["title"] + "\n" + (card["body"] or "")
    reward = bool(re.search("首充|领奖|领取|奖励|发奖|余额|存档", source))
    questions = []
    if "首充" in source and not re.search(
        "每个?(角色|账号|帐号)|按(角色|账号|帐号)", source
    ):
        questions.append("首充资格按账号、角色还是区服计算？")
    if reward and not re.search(r"\d+\s*(金币|枚|个|元|钻|积分)", source):
        questions.append("奖励数值和单位或现有配置依据是什么？")
    if re.search("删除|清空|清除", source) and re.search("数据|存档|账号", source):
        questions.append("数据处置范围、备份和恢复条件是什么？")
    risk = "高" if reward or questions else "低"
    scenarios = {}
    for line in re.split("[。；\n]", source):
        if line.strip():
            for key in validation.criteria(line) or ["R" + quality.digest(line)[:7]]:
                scenarios[key] = (line, line, False)
    if reward:
        for key, action in [
            ("RELOGIN", "重启重登，核对存储和余额"),
            ("RETRY", "断线重试和重复请求"),
            ("RACE", "并发领取与异常输入"),
        ]:
            scenarios[key] = (source, action, True)
    items = [
        dict(
            id=k,
            source=src,
            inferred=guess,
            pre="测试环境，记录初始值",
            action=action,
            expected="与确认规则一致，持久化且不重复发放" if guess else action,
            risk=risk,
            owner="impl",
            method="功能、异常、集成及关联回归" if reward else "静态与功能核对",
            mapping="",
        )
        for k, (src, action, guess) in scenarios.items()
    ]
    return dict(
        source=source,
        risk=risk,
        questions=questions,
        items=items,
        excluded="",
        answer="",
        alternatives=[
            "复用原有状态和事务，核对旧存档兼容性",
            "新增幂等流水，评估迁移和客户端协议影响",
            "保留旧协议和数据备份，异常时撤销补丁并恢复测试快照",
        ]
        if reward
        else [],
    )


def catalog(s, slug):
    return {
        name: dict(
            version=cfg.get("version"),
            fixture=driver.simulated(cfg),
            error=driver.inspect(cfg),
            cases={k: v.get("expect") for k, v in cfg["cases"].items()},
        )
        for name, cfg in driver.registry(s.DATA_DIR, slug).items()
    }


def freeze(s, c, slug, card, d):
    rid = card["root_task_id"]
    current = read(c, slug, "spec", rid)
    if card["stage"] not in ("draft", "human") and card["stage_status"] not in (
        "blocked",
        "waiting_input",
    ):
        raise ValueError("请等待执行结束")
    if card["stage"] != "draft" and not card["checkout"] and not card["graph"]:
        raise ValueError("仅独立工作区可冻结")
    base = derive(card)
    items = d["items"]
    answer = ops.clean(d.get("answer", "")).strip()
    if base["questions"] and not answer:
        raise ValueError("请先回答业务决策问题")
    ids = set()
    registry = catalog(s, slug)
    original = {x["id"]: x for x in base["items"] + current.get("items", [])}
    for item in items:
        if not all(
            isinstance(item.get(k), str) and item[k].strip()
            for k in (
                "id",
                "source",
                "action",
                "expected",
                "pre",
                "risk",
                "owner",
                "method",
            )
        ):
            raise ValueError("验收字段不完整")
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", item["id"])
            or item["id"] in ids
            or item["source"] not in base["source"]
        ):
            raise ValueError("编号重复或原文出处有误")
        ids.add(item["id"])
        if item.get("mapping"):
            name, case = item["mapping"].split("/", 1)
            if registry.get(name, {}).get("fixture") and not getattr(
                s, "OFFLINE_LAB", False
            ):
                raise ValueError("内置夹具只允许在离线演示验收，真实项目需更换驱动")
            if case not in registry.get(name, {}).get("cases", {}):
                raise ValueError("驱动场景未登记")
        elif original.get(item["id"], {}).get("mapping"):
            raise ValueError("不能取消必验驱动")
    if len(items) > 100 or len(json.dumps(items)) > 100000:
        raise ValueError("请拆分超长验收清单")
    if not ids or not ids.issuperset(original):
        raise ValueError("不能移除必验项")
    changed = [x["id"] for x in items if x != original.get(x["id"])]
    if current and not d.get("reason", "").strip():
        raise ValueError("请记录变更原因")
    path = Path(s.project_workdir(slug))
    if not (path / ".git").exists():
        raise ValueError("冻结需要 Git 工程")
    base.update(
        items=items,
        answer=answer,
        excluded=ops.clean(d.get("excluded", "")),
        operator="本机用户",
        changed=changed,
        reason=ops.clean(d.get("reason", "")),
        scope=s.project_scope(slug),
        root=str(path.resolve()),
        baseline=ws.oid(path, "rev-parse", "HEAD"),
        config=quality.digest(quality.configuration(s, slug)),
        drivers=quality.digest(driver.fingerprint(s.DATA_DIR, slug)),
        auto=d.get("auto") is True,
    )
    if ops.clean(json.dumps(items, ensure_ascii=False)) != json.dumps(
        items, ensure_ascii=False
    ):
        raise ValueError("请删除敏感信息")
    if any(
        n["state"] == "running"
        for n in json.loads(card["graph"] or "{}").get("nodes", {}).values()
    ):
        raise ValueError("仍有分支执行中")
    write(c, slug, "spec", rid, base)


def context(c, slug, rid):
    spec = read(c, slug, "spec", rid)
    text = ""
    if spec:
        text = (
            "冻结验收 v%d，逐项对照原话，列出影响、兼容、回滚、遗漏及证据。推断项是风险测试，不得推断业务规则。"
            % spec["rev"]
        )
        text += json.dumps(
            {k: spec[k] for k in ("items", "answer", "excluded", "alternatives")},
            ensure_ascii=False,
        )
    interfaces = read(c, slug, "interface", rid)
    if interfaces:
        text += "\n接口状态：" + json.dumps(interfaces, ensure_ascii=False)
    return text


def validate_config(s, slug, spec):
    if (
        spec["scope"] != s.project_scope(slug)
        or str(Path(s.project_workdir(slug)).resolve()) != spec["root"]
        or spec["config"] != quality.digest(quality.configuration(s, slug))
        or spec["drivers"] != quality.digest(driver.fingerprint(s.DATA_DIR, slug))
    ):
        raise ValueError("范围、规则或驱动变化，请重新确认并复测")


def stamp(s, slug, card, spec, verify=False):
    validate_config(s, slug, spec)
    if card["stage"] != "human" or not card["checkout"]:
        raise ValueError("需独立工作区完成集成后取证")
    archive = s.implementation_archive(slug, card["root_task_id"])
    if verify:
        ws.verify(Path(card["checkout"]), archive)
    return dict(
        spec=spec["rev"],
        archive=str(archive),
        copy=card["checkout"],
        tree=ws.version(archive)["tree"],
    )


def matrix(s, c, slug, card, verify=False):
    rid = card["root_task_id"]
    spec = read(c, slug, "spec", rid)
    if not spec:
        return {}
    try:
        version = stamp(s, slug, card, spec, verify)
    except (ValueError, OSError) as e:
        return dict(error=str(e))
    results = {}
    proof = read(c, slug, "proof", rid)
    for item in spec["items"]:
        k = item["id"]
        r = proof.get("results", {}).get(k, {})
        if r and (
            r["version"] != version
            or int(time.time()) - r["time"] > r.get("maxAge", 86400)
            or not r.get("seal")
            or driver.seal(Path(r["path"])) != r["seal"]
        ):
            r = dict(status="无法验证", reason="副本、条件或证据已失效")
        results[k] = r or dict(
            status="无法验证", reason="待执行" if item.get("mapping") else "待人工补证"
        )
    for row in results.values():
        if row["status"] != "通过":
            row["next"] = diagnose(row.get("reason", ""))
    signed = read(c, slug, "sign", rid)
    token = quality.digest([version, results, proof.get("rev")])
    return dict(
        results=results,
        version=version,
        token=token,
        signed=signed if signed.get("token") == token else None,
    )


def gate(s, c, slug, card):
    m = matrix(s, c, slug, card, True)
    if m and not m.get("signed"):
        raise ValueError(m.get("error") or "请先在逐项验收核对当前版本，补证并确认")
    if read(c, slug, "interface", card["root_task_id"]).get("status") == "待协商":
        raise ValueError("接口未裁定")


def sign(s, c, slug, card, d):
    rid = card["root_task_id"]
    m = matrix(s, c, slug, card, True)
    if not m or m.get("error") or m["token"] != d.get("token"):
        raise ValueError("请刷新后核对实施与证据版本")
    for x in read(c, slug, "spec", rid)["items"]:
        row = m["results"][x["id"]]
        if row.get("fixture") and not getattr(s, "OFFLINE_LAB", False):
            raise ValueError("不能以夹具作为项目验收")
        if row["status"] == "通过":
            continue
        if x.get("mapping") or row["status"] == "失败":
            raise ValueError(x["id"] + " 必验未通过，请复测或返工")
        if (
            not d.get("manual", {}).get(x["id"], "").strip()
            or not d.get("risk", "").strip()
        ):
            raise ValueError("请逐项填写人工实测结论、证据位置及残余风险")
    write(
        c,
        slug,
        "sign",
        rid,
        dict(
            token=m["token"],
            operator="本机用户",
            manual=d.get("manual", {}),
            risk=d.get("risk", ""),
            version=m["version"],
        ),
    )


def test(s, slug, d):
    rid = d["card"]
    with s.wb_connect() as c:
        card, _ = s.dag.load(c, slug, rid)
        if card["revision"] != d["revision"] or card["paused"]:
            raise ValueError("卡片变更或已暂停")
        spec = read(c, slug, "spec", rid)
        if not spec:
            raise ValueError("尚未冻结")
        version = stamp(s, slug, card, spec, True)
        prior = read(c, slug, "proof", rid)
        results = prior.get("results", {})
        items = [
            x
            for x in spec["items"]
            if x.get("mapping") and (not d.get("key") or x["id"] == d["key"])
        ]
        if not items:
            raise ValueError("没有已映射的验收项")
        items.sort(key=lambda x: results.get(x["id"], {}).get("status") != "失败")
        nonce = write(
            c,
            slug,
            "proof",
            rid,
            dict(
                results={
                    k: v
                    for k, v in results.items()
                    if k not in {x["id"] for x in items}
                },
                pending=True,
                version=version,
            ),
        )
    cache = {}
    for x in items:
        mapping = x["mapping"]
        if mapping not in cache:
            cache[mapping] = driver.execute(
                s.DATA_DIR,
                slug,
                Path(card["checkout"]),
                *mapping.split("/", 1),
                version,
            )
        results[x["id"]] = cache[mapping]
    with s.wb_connect() as c:
        c.execute("BEGIN IMMEDIATE")
        live, _ = s.dag.load(c, slug, rid)
        if (
            live["revision"] != card["revision"]
            or stamp(s, slug, live, spec, True) != version
            or read(c, slug, "proof", rid)["rev"] != nonce
        ):
            raise ValueError("复测结果已过期")
        write(c, slug, "proof", rid, dict(results=results, version=version))
        touch(c, slug, rid)
    return {"ok": True}


def touch(c, slug, rid):
    c.execute(
        "UPDATE flow_cards SET updated_at=? WHERE board_slug=? AND root_task_id=?",
        (int(time.time()), slug, rid),
    )


def diagnose(reason):
    for pattern, category, action in [
        ("历史失败|旧故障", "旧故障", "核对基线，另建修复卡"),
        ("范围外|仅客户端|交接", "范围外依赖", "交接服务端，记录未覆盖范围"),
        ("驱动|报告|取证|断言缺失", "测试驱动", "修复登记或取证，单独复测"),
        ("超时|环境|未就绪|不可用", "环境", "检查进程、账号及服务后复测"),
        ("资格|需求|歧义", "需求", "记录业务答复并重新确认"),
        ("方案|设计", "方案", "退回策划，比较备选和回滚"),
        ("合并|冲突|集成|接口", "集成", "协商接口并重跑责任节点"),
        ("断言不符|实现", "实现", "先复测失败项，再回归和集成"),
    ]:
        if re.search(pattern, reason):
            return category + " · " + action
    if re.search("预算|模型|空间|资源|等待|成员|路径", reason):
        return "调度限制 · 核对额度、成员和资源占用，释放后自动复查"
    if re.search("未映射|待执行|补证|失效", reason):
        return "覆盖不足 · 核对映射和版本并单项复测"
    return "责任未定 · 保留副本并补充复现"


def candidates(s, c, slug, card):
    rid = card["root_task_id"]
    root = Path(s.project_workdir(slug))
    spec = read(c, slug, "spec", rid)
    entries = []

    def add(name, text, source, mapping=""):
        if text:
            entries.append(
                dict(
                    name=name,
                    text=ops.clean(text)[:1200],
                    source=rid + " / " + source,
                    module=card["module"],
                    mapping=mapping,
                )
            )

    if s.project_workdir(slug) and (root / ".git").exists():
        try:
            paths = ws.git(root, "ls-files").decode("utf8", "replace").splitlines()
            head = ws.oid(root, "rev-parse", "HEAD")
        except (ValueError, OSError):
            paths = []
            head = ""
        add(
            card["module"] + " 工程入口",
            "\n".join(
                x
                for x in paths
                if x.endswith((".lua", ".py", ".cs", ".ts", ".js", ".cpp"))
            )[:900],
            "git " + head,
        )
    add(card["module"] + " 规则", spec.get("answer"), "确认 v" + str(spec.get("rev")))
    for kind in ("interface", "sign"):
        entry = read(c, slug, kind, rid)
        if entry:
            add(kind + " " + rid, json.dumps(entry, ensure_ascii=False), kind)
    for stage, nid, summary, error in c.execute(
        "SELECT stage,native_task_id,summary,error FROM flow_attempts WHERE board_slug=? AND root_task_id=? AND ended_at IS NOT NULL ORDER BY id DESC LIMIT 10",
        (slug, rid),
    ):
        add(stage + " " + nid, error or summary, nid)
    for row in c.execute(
        "SELECT body FROM resources WHERE slug=? AND kind='proof' AND name=? ORDER BY version DESC LIMIT 30",
        (slug, rid),
    ):
        for key, r in json.loads(row[0])["results"].items():
            if r["status"] == "失败":
                add(
                    "回归 " + key,
                    str(r["actual"]),
                    r["run"],
                    r["driver"] + "/" + r["case"],
                )
    return entries


def reference_snapshot(c, slug, module, brief):
    return [
        dict(name=x["name"], version=x["rev"], source=x["source"], why=x["why"])
        for x in citations(c, slug, module)[:6]
        if f"{x['name']} v{x['rev']}（{x['source']}）" in brief
    ]


def citations(c, slug, module):
    resources = ops.resources(c, slug)
    release = read(c, slug, "release", "current").get("value", "")
    return [
        dict(name=k, why="同项目、模块与适用版本一致", **x["body"])
        for k, x in resources.get("lesson", {}).items()
        if x["body"]["module"] == module
        and x["body"]["status"] == "批准"
        and x["body"]["release"] == release
        and x["body"].get("until", 0) > time.time()
    ]


def lesson(c, slug, d):
    key = d["name"].strip()
    prior = read(c, slug, "lesson", key)
    if not key or prior.get("rev", 0) != d.get("version", 0):
        raise ValueError("知识版本冲突")
    b = d["body"]
    if not all(b.get(k, "").strip() for k in ("module", "text", "source", "release")):
        raise ValueError("需来源、模块、版本及正文")
    if b["status"] not in ("候选", "批准", "撤回"):
        raise ValueError("未知状态")
    if (
        prior.get("status") == "批准"
        and prior["text"] != b["text"]
        and not d.get("resolve")
    ):
        raise ValueError("规则冲突，请人工确认替代")
    write(
        c,
        slug,
        "lesson",
        key,
        dict(
            module=b["module"],
            text=ops.clean(b["text"]),
            source=ops.clean(b["source"]),
            status=b["status"],
            until=int(b["until"]),
            release=b["release"],
            mapping=b.get("mapping", ""),
            replaces=prior.get("rev"),
        ),
    )


def interface(s, c, slug, card, g, d):
    nodes = g["nodes"]
    a, b = d["producer"], d["consumer"]
    if (
        a.startswith("_")
        or b.startswith("_")
        or b not in nodes
        or a not in s.dag.ancestors(nodes, b)
        or g.get("proposal")
    ):
        raise ValueError("请选择有依赖关系的上下游")
    if any(n["state"] == "running" for n in nodes.values()):
        raise ValueError("先等待当前分支结束")
    rid = card["root_task_id"]
    contract = {
        k: ops.clean(d[k]).strip()
        for k in ("producer", "consumer", "fields", "expects", "version", "behavior")
    }
    if not all(contract.values()):
        raise ValueError("接口字段不完整")
    if contract["fields"] != contract["expects"] and not d.get("ruling"):
        nodes[b].update(
            state="question",
            to=a,
            reason="接口冲突 " + str(contract),
            deadline=int(time.time()) + 900,
            consult=False,
        )
        contract.update(status="待协商")
    else:
        contract.update(status="已确认", ruling=ops.clean(d.get("ruling", "")))
        for key, n in nodes.items():
            if key == a or a in s.dag.ancestors(nodes, key):
                n.update(state="waiting", reason="", feedback=str(contract))
    write(c, slug, "interface", rid, contract)
    s.dag.store(c, card, g, "接口协商 " + a + " → " + b)
