"""Offline acceptance demo. All databases, CLIs and repositories are temporary."""

import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_studio as lab
import test_validation as fixtures
import quality
import validation
import operations as ops
import collaboration_engine as dag
import server as s

RUNNER = r"""
import sys,json,re
from pathlib import Path
def arg(k):return sys.argv[sys.argv.index(k)+1]
if "--check" in sys.argv:
    print(json.dumps(dict(ok=True,model=arg("--model"))))
    sys.exit()
text=Path(arg("--brief")).read_text(encoding="utf8")
out=Path(arg("--out"))
model=arg("--model")
result="## 结论：PASS\n阻塞项: 0\n待人工确认: 0\n建议/范围外: 0"
if text.startswith("实施前独立核对"):
    assert "OLD_GUESS" not in text
    result=json.dumps(dict(plan="重连测试",cases=[dict(id="AC04",step="断线重连后不能再领",check="disconnect")]))
elif text.startswith("独立诊断"):
    assert "OLD_GUESS" not in text and "AC03" in text and "expected 10" in text
    result="假设：数据仅存内存\n实验：新进程重新读取余额"
elif out.name=="plan.md":result="AC01 首领 AC02 重复 AC03 重登"
elif "当前节点 _reply_" in text:result="confirmed"
elif "当前节点 client " in text and "ASKME" in text and "confirmed" not in text:result="ASK server: confirm?"
elif out.name=="implementation.md" or "当前节点 client " in text:
    good=model=="backup" or "FIRST" in text or ("SECOND" in text and Path("reward.py").exists())
    Path("reward.py").write_text("from pathlib import Path\np=Path('balance')\ndef login():return int(p.read_text()) if p.exists() else 0\ndef claim(coins):\n if coins:return coins\n "+("p.write_text('10')" if good else "pass")+"\n return 10\n",newline="\n")
    result="已修好 OLD_GUESS"
elif "当前节点 server " in text: Path("server.lua").write_text("server")
out.write_text(result,encoding="utf8")
print(json.dumps(dict(ok=True,model=model,cli="mock",fresh=True)))
"""
DRIVER = """
import reward as r,subprocess,sys
try:
    x=r.claim(r.login())
    assert x==10,"AC01 expected 10"
    assert r.claim(x)==10,"AC02 expected 10"
    value=subprocess.check_output([sys.executable,'-B','-c','import reward;print(reward.login())'])
    assert int(value)==10,"AC03 expected 10 after login"
    print("AC01 awarded 10 AC02 still 10 AC03 reloaded 10")
finally:
    r.p.unlink(missing_ok=True)
"""


class Quality(unittest.TestCase):
    state = lab.Studio.state
    act = lab.Studio.act
    attempts = fixtures.Flow.attempts

    def setUp(self):
        lab.Studio.setUp(self)
        self.queue = fixtures.Queue()
        self.enterContext(
            patch.multiple(
                s,
                stage_executor=lambda stage: self.queue,
                resolve_stage_agent=lambda stage, *a: dict(
                    id=stage,
                    runtime=dict(
                        kind="local", role="code" if stage == "impl" else "docs"
                    ),
                ),
                board_display_name=lambda slug: slug,
                module_context_summary=lambda *a: "",
            )
        )
        (self.data / "stub.py").write_text(RUNNER, encoding="utf8")
        self.rules = self.data / "checks/demo.json"
        self.rules.write_text(
            json.dumps(
                [
                    dict(
                        stage="review",
                        name="lint",
                        argv=["{python}", "-B", "-c", "import reward"],
                    ),
                    dict(
                        stage="verify",
                        name="login",
                        argv=["{python}", "-B", "-c", DRIVER],
                        covers=["AC01", "AC02", "AC03"],
                    ),
                ]
            )
        )
        with s.wb_connect() as c:
            c.execute(
                "INSERT INTO project_checks VALUES('demo',?)",
                (json.dumps(dict(git=True, isolate=True, strict=True, timeout=10)),),
            )
            ops.save(
                c,
                "demo",
                "policy",
                "settings",
                0,
                dict(quality="fast", writers=["docs"]),
            )
            c.execute(
                "UPDATE flow_cards SET body='AC01 首次10 AC02 不增发 AC03 重登保留'"
            )

    def drain(self):
        for _ in range(35):
            if not self.queue.items:
                return self.state()
            self.queue.next()
        self.fail("unbounded retry")

    def test_legacy_comparison(self):
        with s.wb_connect() as c:
            ops.save(c, "demo", "policy", "settings", 1, dict(quality="off"))
        s.start_flow("demo", self.rid)
        card, _ = self.drain()
        self.assertNotEqual(card["stage"], "human")
        self.assertNotIn("backup", [a["model"] for a in self.attempts()])
        with s.wb_connect() as c:
            totals = quality.metrics.outcomes(c, "demo")["groups"]["普通 · legacy"]
        self.assertEqual(totals["blocked"], 1)
        self.assertGreater(totals["calls"], 0)

    def test_reward(self):
        s.start_flow("demo", self.rid)
        card, _ = self.drain()
        attempts = self.attempts()
        self.assertEqual(
            card["stage"],
            "human",
            [(a["stage"], a["error"], a["summary"]) for a in attempts],
        )
        self.assertEqual(
            [a["model"] for a in attempts if a["stage"] == "impl"],
            ["mock", "mock", "backup"],
        )
        self.assertEqual(len([a for a in attempts if a["stage"] == "diagnosis"]), 1)
        self.assertEqual(
            json.loads(attempts[-1]["checks"])["coverage"],
            dict.fromkeys(["AC01", "AC02", "AC03"], "login"),
        )
        s.publish_card("demo", card)
        self.assertTrue((self.root / "reward.py").exists())
        s.publish_card("demo", self.state()[0], True)
        self.assertFalse((self.root / "reward.py").exists())

    def test_branch(self):
        plan = json.loads(json.dumps(dag.EXAMPLE))
        plan["nodes"][0]["checks"] = ["login"]
        self.act("launch", plan=plan)
        card, g = self.drain()
        self.assertEqual(
            card["stage"],
            "human",
            [(k, n.get("reason")) for k, n in g["nodes"].items()],
        )
        self.assertEqual(
            [g["nodes"][k]["round"] for k in ("client", "server", "audit", "_join")],
            [3, 1, 1, 1],
        )
        s.publish_card("demo", card)
        s.publish_card("demo", self.state()[0], True)

    def test_normalization(self):
        self.assertEqual(
            validation.normalized("12:35:44 /tmp/123/a expected 10"),
            validation.normalized("12:34:00 /tmp/456/a expected 10"),
        )
        self.assertNotEqual(
            validation.normalized("AC01 expected 10"),
            validation.normalized("AC02 expected 20"),
        )

    def test_limits_and_causes(self):
        s.start_flow("demo", self.rid)
        card = self.state()[0]
        with s.wb_connect() as c:

            def decide(
                signature="login",
                origin="新增或变化",
                detail="AC03 expected 10",
                pinned=False,
            ):
                return quality.decide(
                    s,
                    c,
                    card,
                    "impl",
                    "run",
                    [
                        dict(
                            name="login",
                            status="fail",
                            origin=origin,
                            detail=detail,
                            signature=signature,
                        )
                    ],
                    ["code", "mock"],
                    1,
                    pinned,
                )

            self.assertEqual(decide(origin="历史失败")["action"], "stop")
            self.assertEqual(decide(detail="服务端未就绪")["action"], "stop")
            quality.record(c, "demo", self.rid, decide())
            self.assertEqual(decide()["action"], "takeover")
            self.assertEqual(decide("other")["action"], "repair")
            self.assertEqual(decide(pinned=True)["action"], "stop")
            for i, policy in enumerate(
                [
                    dict(writers=[]),
                    dict(writers=["docs"], locks={"code": "mock"}),
                    dict(writers=["docs"], project=dict(calls=0)),
                    dict(writers=["docs"], project=dict(cost=5, reserve=1)),
                    dict(writers=["docs"], aliases={"backup": "mock"}),
                ],
                1,
            ):
                ops.save(c, "demo", "policy", "settings", i, policy)
                self.assertEqual(decide()["action"], "stop")

    def test_paused_recovery(self):
        s.start_flow("demo", self.rid)
        while self.state()[0]["round"] < 3 and self.queue.items:
            self.queue.next()
        old = self.queue.items.pop()
        s.SUBMITTED.clear()
        with s.wb_connect() as c:
            c.execute("UPDATE flow_cards SET paused=1")
        s.recover_interrupted()
        self.assertFalse(self.queue.items)
        with s.wb_connect() as c:
            c.execute("UPDATE flow_cards SET paused=0")
        s.recover_interrupted()
        s.recover_interrupted()
        self.assertEqual(len(self.queue.items), 1)
        self.queue.next()
        old[0](*old[1])
        self.assertEqual(self.drain()[0]["stage"], "human")
        self.assertEqual(sum(a["stage"] == "diagnosis" for a in self.attempts()), 1)

    def test_continuation(self):
        stub = self.data / "stub.py"
        stub.write_text(
            RUNNER.replace(
                "    good=model",
                """    if model=="mock":
        Path("partial").write_text("keep")
        print(json.dumps(dict(ok=False,error="quota")))
        sys.exit(1)
    assert Path("partial").read_text()=="keep"
    good=model""",
            ),
            encoding="utf8",
        )
        s.start_flow("demo", self.rid)
        card, _ = self.drain()
        self.assertIn("quota", card["blocked_reason"])
        s.direct_repair(card, [], True)
        card, _ = self.drain()
        self.assertEqual(card["stage"], "human", card["blocked_reason"])
        self.assertNotIn("diagnosis", [a["stage"] for a in self.attempts()])

    def test_join_repair(self):
        plan = json.loads(json.dumps(dag.EXAMPLE))
        plan["nodes"][0]["accept"] = ["AC03 重登"]
        plan["nodes"][1]["accept"] = ["AC02"]
        rules = json.loads(self.rules.read_text())
        rules[1]["covers"] = ["AC03"]
        self.rules.write_text(json.dumps(rules))
        self.act("launch", plan=plan)
        card, g = self.drain()
        self.assertEqual(card["stage"], "human", card["blocked_reason"])
        self.assertEqual(
            [g["nodes"][k]["round"] for k in ("client", "server", "audit", "_join")],
            [3, 1, 3, 3],
        )

    def test_evidence_tamper(self):
        self.success("FIRST", 1)
        last = self.attempts()[-1]
        log = next(Path(last["archive"]).glob("check-*.log"))
        log.write_text("old")
        with self.assertRaisesRegex(ValueError, "证据"):
            s.publish_card("demo", self.state()[0])
        self.assertFalse((self.root / "reward.py").exists())

    def test_drift(self):
        s.start_flow("demo", self.rid)
        self.rules.write_text("[]")
        self.assertIn("版本", self.drain()[0]["blocked_reason"])
        self.assertEqual(len(self.attempts()), 1)

    def test_unsolved(self):
        file = self.data / "stub.py"
        file.write_text(RUNNER.replace('model=="backup"', "False"), encoding="utf8")
        s.start_flow("demo", self.rid)
        card, _ = self.drain()
        self.assertIn("接管后", card["blocked_reason"])
        self.assertEqual(card["round"], 3)

    def test_consult(self):
        with s.wb_connect() as c:
            c.execute("UPDATE flow_cards SET title='FIRST ASKME'")
            ops.save(c, "demo", "policy", "settings", 1, dict(quality="standard"))
        stub = self.data / "stub.py"
        stub.write_text(
            RUNNER.replace(
                'cases=[dict(id="AC04",step="断线重连后不能再领",check="disconnect")]',
                "cases=[]",
            ),
            encoding="utf8",
        )
        self.act("launch", plan=dag.EXAMPLE)
        card, g = self.drain()
        self.assertEqual(card["stage"], "human", card["blocked_reason"])
        self.assertEqual(sum(k.startswith("_reply_") for k in g["nodes"]), 1)

    def test_trials(self):
        with s.wb_connect() as c:
            c.execute("UPDATE flow_cards SET title='FIRST'")
            ops.save(
                c,
                "demo",
                "policy",
                "settings",
                1,
                dict(quality="high", writers=["docs"], project=dict(calls=3)),
            )
        with self.assertRaisesRegex(ValueError, "预算"):
            self.act("trial", valuable=True)
        with s.wb_connect() as c:
            ops.save(
                c,
                "demo",
                "policy",
                "settings",
                2,
                dict(quality="high", writers=["docs"], project=dict(calls=4)),
            )
        stub = self.data / "stub.py"
        stub.write_text(
            RUNNER.replace(
                'cases=[dict(id="AC04",step="断线重连后不能再领",check="disconnect")]',
                "cases=[]",
            )
            .replace(
                'elif out.name=="implementation.md"',
                'elif "当前节点 trial_" in text or out.name=="implementation.md"',
            )
            .replace(
                "    good=model",
                '    assert not Path("reward.py").exists()\n    Path(model).write_text(model)\n    good=model',
            ),
            encoding="utf8",
        )
        self.act("trial", valuable=True)
        card, g = self.drain()
        self.assertEqual(card["stage_status"], "waiting_input", card["blocked_reason"])
        for key in ("trial_code", "trial_docs"):
            self.assertEqual(g["nodes"][key]["state"], "passed", g["nodes"][key])
        self.assertFalse((self.root / "reward.py").exists())
        self.act("select_trial", key="trial_docs")
        card, g = self.drain()
        self.assertEqual(card["stage"], "human", card["blocked_reason"])
        s.publish_card("demo", card)
        self.assertTrue((self.root / "backup").is_file())
        self.assertFalse((self.root / "mock").exists())
        s.publish_card("demo", self.state()[0], True)
        with s.wb_connect() as c:
            stats = quality.metrics.outcomes(c, "demo")["groups"]["多分支 · high"]
        self.assertEqual(
            (stats["first"], stats["decisions"], stats["reopened"]), (1, 1, 1)
        )

    def test_rank(self):
        options = [["docs", "one"], ["docs", "two"]]
        pairs = {
            "art · mock → one": dict(takeovers=5, resolved=1),
            "art · mock → two": dict(takeovers=4, resolved=4),
        }
        self.assertEqual(quality.metrics.rank(options, pairs, "art", "mock"), options)
        pairs["art · mock → two"]["takeovers"] = 5
        self.assertEqual(
            quality.metrics.rank(options, pairs, "art", "mock"), options[::-1]
        )

    def test_standard(self):
        self.omission("standard", 1)

    def test_high(self):
        self.omission("high", 2)

    def omission(self, mode, count):
        with s.wb_connect() as c:
            c.execute("UPDATE flow_cards SET title='FIRST'")
            ops.save(
                c, "demo", "policy", "settings", 1, dict(quality=mode, writers=["docs"])
            )
        rules = json.loads(self.rules.read_text())
        rules.append(
            dict(
                name="disconnect",
                stage="verify",
                paths=["network/*"],
                covers=["AC04"],
                argv=[
                    "{python}",
                    "-B",
                    "-c",
                    DRIVER.replace(
                        "    print(", "    assert r.claim(r.login())==10\n    print("
                    ).replace(
                        "AC01 awarded 10 AC02 still 10 AC03 reloaded 10",
                        "AC04 reconnected no extra coins",
                    ),
                ],
            )
        )
        self.rules.write_text(json.dumps(rules))
        s.start_flow("demo", self.rid)
        card, _ = self.drain()
        self.assertEqual(card["stage"], "human", card["blocked_reason"])
        attempts = self.attempts()
        self.assertEqual(sum(a["stage"] == "preflight" for a in attempts), count)
        impl = next(a for a in attempts if a["stage"] == "impl")
        self.assertIn(
            "断线重连",
            Path(json.loads(impl["dispatch"])["brief"]).read_text(encoding="utf8"),
        )
        self.assertEqual(
            json.loads(attempts[-1]["checks"])["coverage"]["AC04"], "disconnect"
        )

    def test_regression(self):
        rules = json.loads(self.rules.read_text())
        rules.insert(
            1,
            dict(
                stage="review",
                name="regression",
                argv=[
                    "{python}",
                    "-B",
                    "-c",
                    "from pathlib import Path;assert 'write_text' not in Path('reward.py').read_text(), 'new regression'",
                ],
            ),
        )
        self.rules.write_text(json.dumps(rules))
        s.start_flow("demo", self.rid)
        card, _ = self.drain()
        self.assertIn("regression", card["blocked_reason"])
        self.assertEqual(card["round"], 3)
        self.assertFalse((self.root / "reward.py").exists())

    def test_disputed_check(self):
        with s.wb_connect() as c:
            ops.save(c, "demo", "policy", "settings", 1, dict(quality="high"))
        stub = self.data / "stub.py"
        text = RUNNER.replace(
            'step="断线重连后不能再领"', 'step=model+" 断线重连后不能再领"'
        )
        stub.write_text(text, encoding="utf8")
        s.start_flow("demo", self.rid)
        card, _ = self.drain()
        self.assertIn("缺少可信实验", card["blocked_reason"])
        self.assertFalse(any(a["stage"] == "impl" for a in self.attempts()))

    def test_first(self):
        self.success("FIRST", 1)

    def test_second(self):
        self.success("SECOND", 2)

    def success(self, tag, count):
        with s.wb_connect() as c:
            c.execute("UPDATE flow_cards SET title=?", (tag,))
        s.start_flow("demo", self.rid)
        self.assertEqual(self.drain()[0]["stage"], "human")
        self.assertEqual(sum(a["stage"] == "impl" for a in self.attempts()), count)
        self.assertFalse(any(a["stage"] == "diagnosis" for a in self.attempts()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
