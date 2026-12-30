"""Outcome counters, scoped to a single project. No extrapolation from missing events."""

from collections import defaultdict
import json

import operations as ops

MIN_SAMPLE = 5


def counts():
    return dict(
        cards=0,
        decisions=0,
        first=0,
        blocked=0,
        interventions=0,
        reopened=0,
        accepted=0,
        takeovers=0,
        resolved=0,
        rework=0,
        seconds=0,
        cost=0.0,
        calls=0,
        known=0,
    )


def outcomes(c, slug, stats=None):
    stats = stats or ops.report(c, slug)
    events = defaultdict(list)
    for rid, kind in c.execute(
        "SELECT root_task_id,kind FROM flow_events WHERE board_slug=? ORDER BY id",
        (slug,),
    ):
        events[rid].append(kind)
    attempts = defaultdict(list)
    for a in c.execute(
        """SELECT root_task_id,stage,model,checks,decision,round,created_at,ended_at,native_task_id
                          FROM flow_attempts WHERE board_slug=? ORDER BY id""",
        (slug,),
    ):
        attempts[a[0]].append(a)
    moves = defaultdict(list)
    for rid, body in c.execute(
        "SELECT rid,body FROM quality_moves WHERE slug=? ORDER BY rowid", (slug,)
    ):
        moves[rid].append(json.loads(body))
    groups, models, pairs = (
        defaultdict(counts),
        defaultdict(counts),
        defaultdict(counts),
    )
    prices = ops.policy(c, slug).get("prices", {})
    segments = defaultdict(counts)
    effort = ops.resources(c, slug).get("effort", {})
    defects = {
        x["body"]["run"] for x in ops.resources(c, slug).get("defect", {}).values()
    }
    for card in c.execute(
        """SELECT f.*,q.body AS contract FROM flow_cards f LEFT JOIN quality_contract q
                            ON q.slug=f.board_slug AND q.rid=f.root_task_id WHERE f.board_slug=? AND stage!='draft'""",
        (slug,),
    ):
        rid = card["root_task_id"]
        q = json.loads(card["contract"] or "{}")
        mode = q.get("mode", "legacy")
        complex_task = "多分支" if card["graph"] else "普通"
        task = card["module"] or "未分类"
        t = groups[complex_task + " · " + mode]
        t["humanMinutes"] = t.get("humanMinutes", 0) + effort.get(rid, {}).get(
            "body", {}
        ).get("minutes", 0)
        t["timed"] = t.get("timed", 0) + int(rid in effort)
        ev = events[rid]
        decisions = [k for k in ev if k in ("first_accept", "first_return")]
        accepted = "first_accept" in ev
        delivered = bool(decisions or card["stage"] == "human")
        t["cards"] += 1
        t["accepted"] += accepted
        t["first"] += decisions[:1] == ["first_accept"]
        t["decisions"] += bool(decisions)
        t["blocked"] += not delivered and bool(
            card["paused"] or card["stage_status"] in ("blocked", "waiting_input")
        )
        t["reopened"] += "reopened" in ev
        t["interventions"] += sum(
            k
            in (
                "intervention",
                "paused",
                "answered",
                "model_switched",
                "returned",
                "retried",
                "cancelled",
                "revert",
                "manual_node",
            )
            for k in ev
        )
        summary = stats["cards"].get(rid, {})
        for k in ("cost", "seconds", "known", "calls"):
            t[k] += summary.get(k, 0)
        runs = attempts[rid]
        actors = set()
        import assurance

        risk = assurance.derive(dict(card))["risk"]
        participants = set()
        for a in runs:
            e = json.loads(a["checks"] or "{}")
            implementation = (
                a["stage"] == "impl" or a["stage"].startswith("node:") and a["model"]
            )
            if not a["ended_at"] or not e.get("calls"):
                continue
            actual = e.get("actual")
            if not actual or actual == "未上报":
                continue
            key = " · ".join([task, risk, e.get("role") or a["stage"], actual])
            z = segments[key]
            z["calls"] += 1
            z["seconds"] += max(0, a["ended_at"] - a["created_at"])
            z["rework"] += a["round"] > 1
            z["resolved"] += a["round"] > 1 and a["decision"] == "pass"
            z["missed"] = z.get("missed", 0) + int(a["native_task_id"] in defects)
            charge = ops.cost(e, prices.get(a["model"]))
            z["known"] += charge is not None
            if charge is not None:
                z["cost"] += charge
            if key not in participants:
                participants.add(key)
                z["cards"] += 1
                z["decisions"] += bool(decisions)
                z["first"] += decisions[:1] == ["first_accept"]
                z["reopened"] += "reopened" in ev
            if not implementation:
                continue
            group = models[task + " · " + actual]
            group["seconds"] += max(0, a["ended_at"] - a["created_at"])
            cost = ops.cost(e, prices.get(a["model"]))
            group["cost"] += cost or 0
            group["known"] += cost is not None
            group["calls"] += 1
            group["rework"] += a["round"] > 1
            if actual not in actors:
                actors.add(actual)
                group["cards"] += 1
                group["decisions"] += bool(decisions)
                group["first"] += decisions[:1] == ["first_accept"]
        for m in moves[rid]:
            if m["action"] != "takeover":
                continue
            stage = "node:" + m["owner"] if card["graph"] else "impl"
            idx = next(
                (i for i, a in enumerate(runs) if a["native_task_id"] == m["run"]), None
            )
            if idx is None:
                continue
            following = runs[idx + 1 :]
            a = next((a for a in following if a["stage"] == stage), None)
            if not a or not a["ended_at"]:
                continue
            evidence = json.loads(a["checks"] or "{}")
            if evidence.get("actual") != m["target"]:
                continue
            # A later implementation cannot retroactively turn this takeover green.
            rows = [
                r
                for x in following
                if x["decision"] == "pass"
                for r in json.loads(x["checks"] or "{}").get("rows", [])
            ]
            passed = {
                r["name"]
                for r in rows
                if r["status"] == "pass" and not r.get("inconclusive")
            }
            solved = bool(
                delivered
                and m["checks"]
                and set(m["checks"]) <= passed
                and sum(x["stage"] == stage for x in following) == 1
                and a["decision"] == "pass"
            )
            pair = pairs[task + " · " + m["actor"][1] + " → " + m["target"]]
            for group in (t, pair):
                group["takeovers"] += 1
                group["resolved"] += solved
            pair["seconds"] += a["ended_at"] - a["created_at"]
            amount = ops.cost(evidence, prices.get(a["model"]))
            pair["cost"] += amount or 0
            pair["known"] += amount is not None
            pair["calls"] += 1
            pair["rework"] += not solved
    return dict(
        groups=groups, models=models, pairs=pairs, minimum=MIN_SAMPLE, segments=segments
    )


def rank(options, pairs, task, previous):
    scores = []
    for role, model in options:
        t = pairs.get(task + " · " + previous + " → " + model, {})
        if t.get("takeovers", 0) < MIN_SAMPLE:
            return options
        scores.append(t["resolved"] / t["takeovers"])
    return [
        option for _, option in sorted(zip(scores, options), key=lambda pair: -pair[0])
    ]
