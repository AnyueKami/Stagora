"""Offline product acceptance using the same mock CLI and isolated Git as Flow."""

import json
import unittest
from unittest.mock import patch
import test_validation as fixture
import light_acceptance as light

s = fixture.s


class Light(unittest.TestCase):
    setUp = fixture.Flow.setUp
    card = fixture.Flow.card
    attempts = fixture.Flow.attempts
    run_to = fixture.Flow.run_to
    rules_for = fixture.Flow.rules_for

    def test_risk_and_independent_rejection(self):
        self.policy["auto_return_on_reject"] = True
        self.rules_for(0)
        with s.wb_connect() as c:
            c.execute("UPDATE flow_cards SET title='签到每天领取100金币'")
        self.run_to(3)
        runner = self.data / "stub.py"
        runner.write_text(
            """import pathlib,sys,json
def arg(k):return sys.argv[sys.argv.index(k)+1]
assert not pathlib.Path('game.lua').exists()
assert arg('--sandbox')=='read-only'
assert pathlib.Path(arg('--project'))==pathlib.Path.cwd()
text=pathlib.Path(arg('--brief')).read_text(encoding='utf8')
assert all(x in text for x in ('原始需求','100金币','高风险','断线','实施摘要','工程检查','平台功能检查','人工实测清单'))
pathlib.Path(arg('--out')).write_text('## 结论：needs_changes\\n阻塞项: 1\\n待人工确认: 0\\n建议/范围外: 0\\n奖励数值不符合原话',encoding='utf8')
print(json.dumps(dict(ok=True,usage=dict(input_tokens=75,output_tokens=25,cached_input_tokens=20))))
""",
            encoding="utf8",
        )
        self.run_to(1)
        self.assertEqual(
            (self.card()["stage"], self.card()["round"]), ("impl", 2), self.card()
        )
        verify = self.attempts()[3]
        self.assertEqual(verify["decision"], "rejected")
        with patch.object(s, "ai_team_bound", return_value=False):
            usage = s.flow_info("demo", self.rid, True)["stage_usage"]
        self.assertEqual(usage["verify"]["tokens"], 100)
        self.assertEqual(usage["verify"]["calls"], 1)
        self.assertEqual(usage["review"]["unknown"], 1)

    def test_plain_copy(self):
        with s.wb_connect() as c:
            c.execute("UPDATE flow_cards SET title='把“old”改为“new”',body=''")
        (self.root / "notice.txt").write_text("old\n")
        self.rules_for(0)
        self.rules.write_text(json.dumps(json.loads(self.rules.read_text())[:1]))
        runner = self.data / "stub.py"
        runner.write_text(
            runner.read_text(encoding="utf8").replace(
                'pathlib.Path("game.lua").write_text("return 42")',
                'pathlib.Path("notice.txt").write_text("new\\n")',
            ),
            encoding="utf8",
        )
        self.run_to(3)
        runner.write_text("raise AssertionError('unexpected dispatch')")
        self.run_to(1)
        self.assertEqual(self.card()["stage"], "human", self.card())
        e = json.loads(self.attempts()[3]["checks"])
        self.assertEqual((e["calls"], e["tokens"], e["manual"]), (0, 0, True))
        self.assertFalse(
            light.exact_text(
                "把“old”改为“new”",
                dict(head="x", files=["a.txt"], diff="-old\n+new\n+other"),
            )
        )

    def test_long_prompt_manual(self):
        self.rules_for(0)
        self.rules.write_text(
            self.rules.read_text().replace("scenario ok", "AC01 scenario ok")
        )
        with s.wb_connect() as c:
            c.execute("UPDATE flow_cards SET body=?", ("abcdef" * 3000,))
        self.run_to(4)
        self.assertEqual(self.card()["stage"], "human", self.card())
        verify = self.attempts()[-1]
        self.assertTrue(json.loads(verify["dispatch"])["light"]["clipped"])
        self.assertLess(json.loads(verify["checks"])["input_chars"], 4000)

    def test_usage_retries(self):
        group = light.totals(
            [
                dict(stage=stage, checks=json.dumps(e), native_task_id="local:test")
                for stage, e in [
                    ("impl", dict(calls=1, tokens=120)),
                    ("impl", dict(calls=1, tokens=50)),
                    ("impl", dict(calls=1)),
                    ("diagnosis", dict(calls=1, tokens=65)),
                    ("verify", dict(calls=0, tokens=0)),
                ]
            ]
        )
        self.assertEqual(
            group["impl"], dict(tokens=170, calls=3, rounds=3, unknown=1, measured=2)
        )
        self.assertEqual(group["diagnosis"]["tokens"], 65)
        self.assertEqual(group["verify"]["unknown"], 0)

    def test_full(self):
        self.policy["verify_mode"] = "full"
        self.run_to(4)
        self.assertEqual(self.card()["stage"], "human")
        self.assertNotIn("light", json.loads(self.attempts()[-1]["dispatch"]))
