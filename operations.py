"""Local persistence, concurrency, operator policy and reporting."""

from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time


@contextmanager
def connect(path):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def exclusive(path):
    handle = open(str(path) + ".lock", "a+b")
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        handle.close()
        raise ValueError("该数据库已有调度器") from e
    return handle


def atomic(path, text, encoding="utf8"):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
    try:
        temp.write_text(text, encoding=encoding)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def clean(text):
    return re.sub(
        r"(?i)(bearer\s+|(?:[\w-]*(?:api[_-]?key|token|secret|password))['\"]?\s*[:=]\s*['\"]?|sk-)[^\s,'\"}]+",
        r"\1***",
        str(text),
    )


def migrate(c):
    cols = {r[1] for r in c.execute("pragma table_info(flow_cards)")}
    for name, decl in (
        ("revision", "INTEGER DEFAULT 0 NOT NULL"),
        ("graph", "TEXT DEFAULT '' NOT NULL"),
    ):
        if name not in cols:
            c.execute(f"ALTER TABLE flow_cards ADD COLUMN {name} {decl}")
    c.executescript("""
    CREATE TRIGGER IF NOT EXISTS card_revision AFTER UPDATE ON flow_cards
    WHEN new.revision=old.revision BEGIN
      UPDATE flow_cards SET revision=old.revision+1 WHERE rowid=new.rowid;
    END;
    CREATE TABLE IF NOT EXISTS resources(
      slug TEXT, kind TEXT, name TEXT, version INTEGER, body TEXT, created INTEGER,
      PRIMARY KEY(slug,kind,name,version));
    CREATE TABLE IF NOT EXISTS native_pending(
      slug TEXT, rid TEXT, body TEXT, PRIMARY KEY(slug,rid));
    CREATE TABLE IF NOT EXISTS publication_log(
      slug TEXT, rid TEXT, reverse INTEGER, archive TEXT, PRIMARY KEY(slug,rid));
    CREATE TRIGGER IF NOT EXISTS acceptance_event AFTER UPDATE OF stage ON flow_cards
    WHEN (old.stage='human' AND new.stage NOT IN ('human','draft')) OR
         (old.stage='done' AND new.stage='human') BEGIN
      INSERT INTO flow_events(board_slug,root_task_id,stage,kind,detail,created_at)
      VALUES(new.board_slug,new.root_task_id,new.stage,
        CASE WHEN old.stage='done' THEN 'reopened' WHEN new.stage='done' THEN 'first_accept'
        ELSE 'first_return' END,'人工验收状态变更',strftime('%s','now'));
    END;
    CREATE TABLE IF NOT EXISTS quality_contract(
      slug TEXT,rid TEXT,body TEXT,PRIMARY KEY(slug,rid));
    CREATE TABLE IF NOT EXISTS quality_moves(
      slug TEXT,rid TEXT,run TEXT,body TEXT,PRIMARY KEY(slug,rid,run));
    CREATE INDEX IF NOT EXISTS resources_by_kind ON resources(kind,slug,name,version DESC);
    CREATE INDEX IF NOT EXISTS active_cards ON flow_cards(stage_status);
    """)


def resources(c, slug, history=False):
    result = {}
    for r in c.execute(
        "SELECT * FROM resources WHERE slug=? ORDER BY version DESC", (slug,)
    ):
        d = dict(r)
        d["body"] = json.loads(d["body"])
        items = result.setdefault(r["kind"], {})
        if history:
            items.setdefault(r["name"], []).append(d)
        else:
            items.setdefault(r["name"], d)
    return result


def save(c, slug, kind, name, version, body):
    if (
        kind not in ("memory", "shared", "template", "policy")
        or not name.strip()
        or len(name) > 100
    ):
        raise ValueError("资源名称或类型无效")
    if not isinstance(body, dict) or len(json.dumps(body)) > 100000:
        raise ValueError("内容格式或长度无效")
    if kind in ("memory", "shared"):
        body = {
            k: ops_value
            for k, ops_value in body.items()
            if k in ("source", "text", "module", "card", "invalid", "confirmed")
        }
        if clean(name) != name or clean(body.get("text", "")) != body.get("text", ""):
            raise ValueError("请移除密钥和凭据")
        if not all(
            isinstance(body.get(k, ""), str)
            for k in ("source", "module", "card", "text")
        ) or not body.get("text"):
            raise ValueError("请填写内容和来源")
        if kind == "shared":
            if body.get("confirmed") is not True or re.search(
                r"[/\\]|https?:|@|sk-|(?i:token|password|secret)", name + body["text"]
            ):
                raise ValueError("共享前须确认脱敏并移除路径和标识")
            slug = "*"
            body = dict(
                text=body["text"],
                invalid=bool(body.get("invalid")),
                source="人工脱敏共享",
            )
        elif not body.get("source"):
            raise ValueError("请注明来源")
    if kind == "policy":
        validate_policy(body)
        name = "settings"
    try:
        c.execute(
            "INSERT INTO resources SELECT ?,?,?,?,?,? WHERE ?=coalesce((SELECT max(version) FROM resources WHERE slug=? AND kind=? AND name=?),0)",
            (
                slug,
                kind,
                name,
                version + 1,
                json.dumps(body, ensure_ascii=False),
                int(time.time()),
                version,
                slug,
                kind,
                name,
            ),
        )
        if not c.execute("SELECT changes()").fetchone()[0]:
            raise ValueError("配置已有更新，请刷新")
    except sqlite3.IntegrityError as exc:
        raise ValueError("版本冲突") from exc


def memory(c, slug, module, rid, query):
    matches = []
    for scope, kind in ((slug, "memory"), ("*", "shared")):
        for name, item in resources(c, scope).get(kind, {}).items():
            b = item["body"]
            if (
                b.get("invalid")
                or b.get("module") not in (None, "", module)
                or b.get("card") not in (None, "", rid)
            ):
                continue
            score = (
                10 * bool(b.get("card"))
                + 5 * bool(b.get("module"))
                + sum(t in query for t in name.split())
            )
            if scope == "*" and not score:
                continue
            matches.append(
                (
                    score,
                    item["created"],
                    f"{name} v{item['version']}（{b['source'][:80]}）：{b['text'][:300]}",
                )
            )
    import assurance
    references = assurance.citations(c, slug, module)
    return "\n".join([m[2] for m in sorted(matches, reverse=True)[:4]] +
        [f"{x['name']} v{x['rev']}（{x['source']}）：{x['text'][:500]}" for x in references[:6]])


def policy(c, slug):
    r = c.execute(
        "SELECT body FROM resources WHERE slug=? AND kind='policy' ORDER BY version DESC LIMIT 1",
        (slug,),
    ).fetchone()
    return json.loads(r[0]) if r else {}


def validate_policy(p):
    def number(n):
        if type(n) not in (float, int) or not math.isfinite(n) or n < 0:
            raise ValueError("费用和预算应为非负数")

    if not isinstance(p, dict):
        raise ValueError("策略格式错误")
    for key in ("prices", "cards", "profiles", "project", "locks"):
        if not isinstance(p.get(key, {}), dict):
            raise ValueError(key + " 应为对象")
    if (
        set(p) - {"project", "cards", "profiles", "parallel", "prices", "auto", "locks", "quality", "writers", "aliases"}
        or type(p.get("auto", False)) is not bool
    ):
        raise ValueError("策略字段错误或 auto 不是布尔值")
    if not all(isinstance(v, str) for v in p.get("locks", {}).values()):
        raise ValueError("锁定模型需填写模型名")
    if p.get("quality","off") not in ("off","fast","standard","high"):
        raise ValueError("未知质量模式")
    if not isinstance(p.get("writers",[]),list) or any(x not in ("docs","code") for x in p.get("writers",[])):
        raise ValueError("接管只支持 code 或独立 Codex 写入")
    if not isinstance(p.get("aliases",{}),dict) or not all(isinstance(x,str) and x.strip() for x in p.get("aliases",{}).values()):
        raise ValueError("模型别名需映射到底层模型名")
    for price in p.get("prices", {}).values():
        if not isinstance(price, list) or len(price) != 3:
            raise ValueError("每百万 Token 单价需填写 [输入,输出,缓存读取]")
        for n in price:
            number(n)
    for limit in [p.get("project", {}), *p.get("cards", {}).values()]:
        if not isinstance(limit, dict) or set(limit) - {"calls", "cost", "reserve", "tokens", "token_reserve", "max_steps"}:
            raise ValueError("预算包含未知字段")
        for n in limit.values():
            number(n)
        if type(limit.get("calls", 0)) is not int:
            raise ValueError("派发上限必须是整数")
        if any(type(limit.get(k, 0)) is not int for k in ("tokens", "token_reserve", "max_steps")):
            raise ValueError("Token 和工具轮数须为整数")
        if not 1 <= limit.get("max_steps", 1) <= 10000:
            raise ValueError("Reasonix 工具轮数应为 1–10000")
        if "tokens" in limit and not limit.get("token_reserve"):
            raise ValueError("启用 Token 预算需填写单次预留")
        if "cost" in limit and not limit.get("reserve"):
            raise ValueError("启用金额预算需设置单次调用预留 reserve")
    for profile in p.get("profiles", {}).values():
        if (
            not isinstance(profile, dict)
            or type(profile.get("available", True)) is not bool
            or not isinstance(profile.get("skills", ""), str)
            or type(profile.get("limit", 1)) is not int
            or not 1 <= profile.get("limit", 1) <= 8
        ):
            raise ValueError("成员档案需包含文本技能和 1–8 的并发上限")
    if type(p.get("parallel", 2)) is not int or not 1 <= p.get("parallel", 2) <= 6:
        raise ValueError("项目并发范围 1–6")


def usage(info):
    u = info.get("usage") or {}
    if not isinstance(u, dict):
        return {}
    d = {
        k: u[k]
        for k in (
            "input_tokens",
            "output_tokens",
            "cached_input_tokens",
            "total_tokens",
            "requests",
        )
        if type(u.get(k)) is int and u[k] >= 0
    }
    if "input_tokens" in d and "output_tokens" in d:
        combined = d["input_tokens"] + d["output_tokens"]
        if (
            d.get("total_tokens", combined) != combined
            or d.get("cached_input_tokens", 0) > d["input_tokens"]
        ):
            return {}
        d["total_tokens"] = combined
    return (
        dict(usage=d, tokens=d.get("total_tokens"))
        if "total_tokens" in d
        else (dict(usage=d) if d else {})
    )


def cost(e, price):
    u = e.get("usage", {})
    if not price or "input_tokens" not in u or "output_tokens" not in u:
        return None
    if "cached_input_tokens" not in u and price[0] != price[2]:
        return None
    cached = u.get("cached_input_tokens", 0)
    if cached > u["input_tokens"]:
        return None
    return (
        (u["input_tokens"] - cached) * price[0]
        + u["output_tokens"] * price[1]
        + cached * price[2]
    ) / 1e6


def failure(reason):
    for pattern, hint in (
        ("预算|额度|quota|429", "成本 · 检查余额、预算和候选模型"),
        ("冲突|改变|偏离|覆盖", "版本冲突 · 核对补丁和基线"),
        ("超时|timeout|中断", "中断 · 检查进程与目录后再试"),
        ("检查|验证|报告|验收|不通过", "质量 · 查阅失败日志后局部返工"),
    ):
        if re.search(pattern, reason, re.I):
            return hint
    return "执行 · 检查环境、登录与交付文件"


def report(c, slug):
    p = policy(c, slug)
    cards, agents, models = {}, {}, {}
    total = {}
    for r in c.execute(
        "SELECT root_task_id,title,stage,stage_status,blocked_reason,paused FROM flow_cards WHERE board_slug=?",
        (slug,),
    ):
        cards[r[0]] = dict(r)
    live = {
        x[0]
        for x in c.execute(
            "SELECT current_task_id FROM flow_cards WHERE board_slug=? AND current_task_id IS NOT NULL",
            (slug,),
        )
    }
    for r in c.execute(
        "SELECT root_task_id,agent,model,decision,created_at,ended_at,checks,error,summary,round,native_task_id FROM flow_attempts WHERE board_slug=? ORDER BY id",
        (slug,),
    ):
        e = json.loads(r["checks"] or "{}")
        unknown = int(
            "calls" not in e
            and r["native_task_id"].startswith("local:")
            and bool(r["ended_at"])
        )
        calls = e.get("calls", int(not r["native_task_id"].startswith("local:")))
        active = not r["ended_at"] and (
            r["native_task_id"] in live or r["native_task_id"].startswith("local:")
        )
        amount = cost(e, p.get("prices", {}).get(r["model"])) if calls else None
        card = cards.get(r[0], {})
        if r["decision"] in ("invalid", "fail", "interrupted", "rejected", "error"):
            card["advice"] = failure(r["error"] or r["summary"])
        role = e.get("role") or r["agent"]
        for t in (
            card,
            total,
            agents.setdefault(role, {}),
            models.setdefault(r["model"], {}),
        ):
            for key, value in dict(
                calls=calls,
                unreported=unknown,
                known=int(amount is not None),
                cost=amount or 0,
                tokens=e.get("tokens") or 0,
                measured=int(e.get("tokens") is not None),
                **{
                    k: e.get("usage", {}).get(k, 0)
                    for k in ("input_tokens", "output_tokens", "cached_input_tokens")
                },
                **{
                    k + "_samples": int(k in e.get("usage", {}))
                    for k in ("input_tokens", "output_tokens", "cached_input_tokens")
                },
                chars=e.get("input_chars", 0) + e.get("output_chars", 0),
                seconds=max(
                    0,
                    (r["ended_at"] or (int(time.time()) if active else r["created_at"]))
                    - r["created_at"],
                ),
                active=int(active),
                samples=int(bool(r["ended_at"])),
                passed=int(r["decision"] == "pass"),
                rework=int(r["round"] > 1 and bool(r["ended_at"])),
                token_pending=int(bool(calls and active and e.get("tokens") is None)),
                token_unknown=int(bool(calls and not active and e.get("tokens") is None)),
                pending=int(bool(calls and active and amount is None)),
            ).items():
                t[key] = t.get(key, 0) + value
    return dict(total=total, cards=cards, agents=agents, models=models)


def runner_limits(c, slug, rid, evidence, retry=False):
    if evidence.get("role") != "code":
        return []
    p = policy(c, slug)
    limits = [p.get("project", {}), p.get("cards", {}).get(rid, {})]
    steps = min((b["max_steps"] for b in limits if "max_steps" in b),
                default=32 if retry else 80)
    evidence["max_steps"] = steps
    return ["--max-steps", str(steps)]


def guard(c, slug, rid, model, count=1):
    p = policy(c, slug)
    limits = [p.get("project"), p.get("cards", {}).get(rid)]
    if not any(b and ("tokens" in b or "cost" in b or "calls" in b) for b in limits):
        return
    stats = report(c, slug)
    for limit, t in zip(limits, [stats["total"], stats["cards"].get(rid, {})]):
        if not limit:
            continue
        if "calls" in limit and t.get("calls", 0) + count > limit["calls"]:
            raise ValueError("调用预算已用尽")
        if "tokens" in limit:
            if t.get("unreported") or t.get("token_unknown"):
                raise ValueError("Token 预算暂停：历史用量未知")
            reserved = (count + t.get("token_pending", 0)) * limit["token_reserve"]
            if t.get("tokens", 0) + reserved > limit["tokens"]:
                raise ValueError("Token 预算不足以预留下一次派发")
        if "cost" in limit:
            if (
                t.get("unreported")
                or model not in p.get("prices", {})
                or t.get("calls", 0) > t.get("known", 0) + t.get("pending", 0)
            ):
                raise ValueError("预算暂停：单价或历史用量未知")
            if (
                t.get("cost", 0) + (count + t.get("pending", 0)) * limit["reserve"]
                > limit["cost"]
            ):
                raise ValueError("金额预算不足以预留下一次调用")


def select_model(c, slug, role, pool, locked="", default="", rid=""):
    p = policy(c, slug)
    profile = p.get("profiles", {}).get(role, {})
    if profile.get("available") is False:
        raise ValueError(role + " 已标为不可用")
    if locked and p.get("locks", {}).get(role) not in (None,"",locked):
        raise ValueError("与项目锁定模型冲突")
    locked = locked or p.get("locks", {}).get(role, "")
    if locked:
        if locked not in pool:
            raise ValueError("锁定模型不在候选池")
        return locked
    if p.get("auto") is not True or len(pool) < 2:
        return default or pool[0]
    limits=[p.get("project",{}),p.get("cards",{}).get(rid,{})]
    if any("cost" in limit for limit in limits):
        pool=[m for m in pool if m in p.get("prices",{})]
        if not pool:raise ValueError("预算暂停：无已计价候选模型")
        if default not in pool:default=""
    stats = report(c, slug)["models"]
    if any(stats.get(m,{}).get("samples",0)<5 for m in pool):
        return default or pool[0]

    def score(m):
        t = stats.get(m, {})
        return (
            (1 + t.get("passed", 0)) / (2 + t.get("samples", 0)),
            -t.get("active", 0),
            -sum(p.get("prices", {}).get(m, [1e9])),
        )

    return max(pool, key=score)


def claim(c, card, stage, nid, number, agent, checkout, source):
    if not c.execute(
        """UPDATE flow_cards SET stage=?,stage_status='queued',current_task_id=?,round=?,
        current_agent=?,updated_at=?,checkout=?,source_dir=?,paused=0,pause_reason='',blocked_reason='',waiting_question=''
        WHERE board_slug=? AND root_task_id=? AND revision=? AND current_task_id IS ? AND graph=''""",
        (
            stage,
            nid,
            number,
            agent,
            int(time.time()),
            checkout,
            source if checkout else "",
            card["board_slug"],
            card["root_task_id"],
            card["revision"],
            card["current_task_id"],
        ),
    ).rowcount:
        raise ValueError("执行已更新，请刷新后操作")
    # Invalidate downstream evidence only after a successful claim in this same transaction.
    stages = ("plan", "impl", "review", "verify")
    if (
        stage in stages
        and card["stage"] in (*stages, "human")
        and (
            card["stage"] == "human"
            or stages.index(stage) < stages.index(card["stage"])
        )
    ):
        for downstream in stages[stages.index(stage) + 1 :]:
            c.execute(
                """UPDATE flow_attempts SET decision='stale' WHERE board_slug=? AND root_task_id=?
                         AND stage=? AND decision='pass' AND native_task_id IS NOT ?""",
                (
                    card["board_slug"],
                    card["root_task_id"],
                    downstream,
                    card["current_task_id"],
                ),
            )


def check_previous_pid(path):
    """Older versions do not take the scheduler lease. Guard alternate ports too."""
    if not path.is_file() or os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    raw = path.read_text(encoding="ascii").strip()
    if not raw.isdigit() or not 0 < int(raw) < 2**32:
        raise ValueError("PID 文件无效，请核对旧服务")
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    h = k.OpenProcess(0x100000, False, int(raw))
    if h:
        try:
            if k.WaitForSingleObject(wintypes.HANDLE(h), 0) != 0:
                raise ValueError("旧服务 PID 仍在使用，请先核对并关闭旧工作台")
        finally:
            k.CloseHandle(wintypes.HANDLE(h))
    elif ctypes.get_last_error() != 87:
        raise ValueError("无法确认旧服务已结束，请核对 PID")
