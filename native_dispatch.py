"""Persist intent before invoking Hermes. Reconcile by key without reissuing create."""

import json
import sqlite3
import time

import operations as ops


def lookup(s, slug, key):
    with s.kanban_connect(slug) as c:
        if "idempotency_key" not in {
            r[1] for r in c.execute("pragma table_info(tasks)")
        }:
            return None
        hits = c.execute(
            "SELECT id FROM tasks WHERE idempotency_key=?", (key,)
        ).fetchall()
        if len(hits) > 1:
            raise ValueError("Hermes 返回多个同键任务，请人工核对")
        return hits[0][0] if hits else ""


def finish(s, slug, rid, spec, nid):
    with s.wb_connect() as c:
        c.execute("BEGIN IMMEDIATE")
        card, _ = s.dag.load(c, slug, rid)
        if (
            card["current_task_id"] != spec["previous"]
            or card["revision"] != spec["revision"]
        ):
            raise ValueError("Hermes 交接时卡片已更新，请核对原生编号 " + nid)
        c.execute(
            """INSERT INTO flow_attempts(board_slug,root_task_id,stage,round,native_task_id,
            agent,model,provider,module,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                slug,
                rid,
                spec["stage"],
                spec["number"],
                nid,
                spec["agent"],
                spec["model"],
                spec["provider"],
                spec["module"],
                spec["created"],
            ),
        )
        c.execute(
            "INSERT OR IGNORE INTO frozen_templates VALUES(?,?,?)",
            (slug, rid, json.dumps(spec["definitions"])),
        )
        ops.claim(c, card, spec["stage"], nid, spec["number"], spec["profile"], "", "")
        c.execute("DELETE FROM native_pending WHERE slug=? AND rid=?", (slug, rid))


def create(s, card, args, key, **spec):
    slug, rid = card["board_slug"], card["root_task_id"]
    spec.update(
        key=key,
        created=int(time.time()),
        previous=card["current_task_id"],
        revision=card["revision"],
    )
    with s.wb_connect() as c:
        c.execute("BEGIN IMMEDIATE")
        p = ops.policy(c, slug)
        if any(
            "cost" in limit or "tokens" in limit
            for limit in (p.get("project", {}), p.get("cards", {}).get(rid, {}))
        ):
            raise ValueError(
                "预算暂停：Hermes 原生通道无法核实金额或 Token，请使用派发次数上限"
            )
        ops.guard(c, slug, rid, spec["model"])
        if not c.execute(
            """INSERT OR IGNORE INTO native_pending SELECT ?,?,? FROM flow_cards
            WHERE board_slug=? AND root_task_id=? AND revision=? AND current_task_id IS ?""",
            (
                slug,
                rid,
                json.dumps(spec),
                slug,
                rid,
                spec["revision"],
                spec["previous"],
            ),
        ).rowcount:
            raise ValueError("存在未完成的原生交接或卡片已变化")
    code, out = s.run_hermes(args, timeout=90)
    found = lookup(s, slug, key)
    nid = found or (s.parse_task_id(out) if not code and found is None else "")
    if not nid:
        with s.wb_connect() as c:
            c.execute("DELETE FROM native_pending WHERE slug=? AND rid=?", (slug, rid))
        raise ValueError(
            "创建阶段任务失败或无匹配记录：" + ops.clean(out or f"exit {code}")[:400]
        )
    finish(s, slug, rid, spec, nid)
    return nid


def recover(s):
    with s.wb_connect() as c:
        pending = c.execute("SELECT * FROM native_pending").fetchall()
    for slug, rid, body in pending:
        spec = json.loads(body)
        try:
            nid = lookup(s, slug, spec["key"])
            if nid:
                finish(s, slug, rid, spec, nid)
                s.flow_event(
                    slug,
                    rid,
                    spec["stage"],
                    "recovery",
                    "已核对 Hermes 原生任务 " + nid,
                )
            elif nid == "":
                with s.wb_connect() as c:
                    c.execute(
                        "DELETE FROM native_pending WHERE slug=? AND rid=?", (slug, rid)
                    )
                s.flow_event(
                    slug,
                    rid,
                    spec["stage"],
                    "recovery",
                    "原生任务未创建，已释放派发记录",
                )
            else:
                raise ValueError("旧版 Hermes 不支持幂等键查询")
        except (ValueError, OSError, sqlite3.Error) as exc:
            s.flow_event(slug, rid, spec["stage"], "recovery_error", ops.clean(exc))
