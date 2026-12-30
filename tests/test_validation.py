"""Isolated integration tests. No Hermes, network, live DB or model required."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server as s
import validation as v

PASS = "## 结论：PASS\n阻塞项: 0\n待人工确认: 0\n建议/范围外: 0\n"


class RuntimeDetection(unittest.TestCase):
    def test_stale_codex_config(self):
        from runtime_locator import codex_directory
        with tempfile.TemporaryDirectory() as d:
            cli = Path(d) / "codex.exe"
            cli.touch()
            with patch("runtime_locator.shutil.which", return_value=str(cli)):
                self.assertEqual(codex_directory(str(cli.parent / "obsolete")), cli.parent)

    def test_missing_runtime_is_not_request_failure(self):
        with patch.object(s, "_find_codex_bin", return_value=None):
            result = s.ai_team_status()
        self.assertTrue(result["ok"])
        self.assertFalse(result["ready"])
        self.assertTrue(result["members"][0]["reason"])


class Queue:
    def __init__(self):
        self.items = []

    def submit(self, func, *args):
        self.items.append((func, args))

    def next(self):
        func, args = self.items.pop(0)
        func(*args)


class Flow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = self.data = Path(temp.name)
        root = self.root = data / "game"
        root.mkdir()
        (data / "checks").mkdir()
        self.rules = data / "checks" / "demo.json"
        self.queue = Queue()
        for args in (["init", "-q"], ["-c", "user.name=Test", "-c", "user.email=test@example.org",
                                      "commit", "--allow-empty", "-qm", "initial"]):
            subprocess.run(["git", *args], cwd=root, check=True)
        runner = data / "stub.py"
        runner.write_text('''import pathlib,sys,json
out = pathlib.Path(sys.argv[sys.argv.index("--out")+1])
if out.name == "implementation.md":
    pathlib.Path("game.lua").write_text("return 42")
out.write_text("AC01 enter game" if out.name=="plan.md" else %r, encoding="utf8")
print(json.dumps({"ok":True}))
''' % PASS, encoding="utf8")
        self.policy = dict(s.DEFAULT_FLOW_POLICY, auto_complete="after_verify", auto_return_on_reject=False)
        self.enterContext(patch.multiple(s, DATA_DIR=data, TMP_DIR=data, WB_DB=data/"test.db",
            SUBMITTED=set(), AI_TEAM_RUNNER=runner, project_workdir=lambda slug: str(root),
            board_display_name=lambda slug: slug, role_model_options=lambda role: ["mock"],
            resolve_stage_agent=lambda *a: {"id":"mock","runtime":{"kind":"local","role":"docs"}},
            stage_executor=lambda stage:self.queue, maybe_dispatch=lambda *a:None,
            load_ai_team_config=lambda:{"enabled":True}, load_flow_policy=lambda:self.policy,
            stage_runtime=lambda *a:{}, module_context_summary=lambda *a:""))
        s.init_wb_db()
        self.rid, _ = s.create_business_card("demo", "demo", "test", "art", "normal")
        s.start_flow("demo", self.rid)

    def card(self):
        with s.wb_connect() as c:
            return dict(c.execute("SELECT * FROM flow_cards").fetchone())

    def attempts(self):
        with s.wb_connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM flow_attempts ORDER BY id")]

    def rules_for(self, exit_code):
        self.rules.write_text(json.dumps([{"name":stage, "stage":stage,
            "argv":[sys.executable, "-c", "import sys;print('scenario ok');sys.exit(%d)" % exit_code]}
            for stage in ("review","verify")]), encoding="utf8")

    def run_to(self, count):
        for _ in range(count):
            self.assertTrue(self.queue.items, self.card())
            self.queue.next()

    def test_unmapped_success_requires_human(self):
        self.rules_for(0)
        self.run_to(4)
        self.assertEqual(self.card()["stage"],"human")
        self.assertEqual(json.loads(self.attempts()[-1]["checks"])["coverage"],{"AC01":"待人工"})

    def test_validated_auto_completion(self):
        self.rules_for(0)
        self.rules.write_text(self.rules.read_text().replace("scenario ok","AC01 scenario ok"))
        self.run_to(4)
        self.assertEqual(self.card()["stage"], "done", self.attempts())
        attempts = self.attempts()
        self.assertEqual(len({a["archive"] for a in attempts}), 4)
        review = next(self.data.glob("*-review-r1-*.md")).read_text(encoding="utf8")
        verify = next(self.data.glob("*-verify-r1-*.md")).read_text(encoding="utf8")
        self.assertIn("return 42", review)
        self.assertNotIn("return 42", verify)
        self.assertIn("AC01", verify)
        self.assertEqual(s.read_attachment("demo", attempts[0]["native_task_id"], "plan.md")[0], b"AC01 enter game")

    def test_no_tests_require_human(self):
        self.run_to(4)
        self.assertEqual(self.card()["stage"], "human")
        self.assertTrue(json.loads(self.attempts()[-1]["checks"])["manual"])

    def test_test_failure_no_model(self):
        self.rules_for(1)
        self.run_to(3)
        last = self.attempts()[-1]
        self.assertEqual(last["decision"], "rejected", last)
        self.assertEqual(json.loads(last["checks"])["calls"], 0)
        self.assertEqual(self.card()["stage_status"], "waiting_input")

    def test_automatic_return(self):
        self.policy["auto_return_on_reject"] = True
        self.rules_for(1)
        self.run_to(3)
        self.assertEqual(self.card()["stage"], "impl")
        self.assertEqual(self.card()["round"], 2)
        self.assertEqual(self.attempts()[2]["decision"], "rejected")

    def test_rework_brief_and_limit(self):
        self.policy["auto_return_on_reject"] = True
        self.rules_for(1)
        runner = self.data / "stub.py"
        runner.write_text(runner.read_text(encoding="utf8").replace(
            '    pathlib.Path("game.lua").write_text',
            '    assert sys.argv[sys.argv.index("--max-steps")+1] == ("32" if pathlib.Path("game.lua").exists() else "80")\n    pathlib.Path("game.lua").write_text'
        ), encoding="utf8")
        with patch.object(s, "resolve_stage_agent", return_value={"id":"mock","runtime":{"kind":"local","role":"code"}}):
            self.run_to(4)
        attempts = [r for r in self.attempts() if r["stage"] == "impl"]
        self.assertEqual([a["decision"] for a in attempts], ["pass", "pass"])
        self.assertEqual([json.loads(a["checks"])["max_steps"] for a in attempts], [80, 32])
        brief = Path(json.loads(attempts[-1]["dispatch"])["brief"]).read_text(encoding="utf8")
        for hint in ("本轮局部返工", "AC01 enter game", "game.lua", "退回意见"):
            self.assertIn(hint, brief)

    def test_partial_failed_impl_is_rechecked(self):
        self.run_to(1)
        runner=self.data/"stub.py"
        old=runner.read_bytes()
        runner.write_text("from pathlib import Path;Path('unfinished.lua').write_text('partial');raise SystemExit(1)")
        self.run_to(1)
        self.assertEqual(self.card()["stage_status"],"waiting_input")
        runner.write_bytes(old)
        s.create_stage_task("demo",self.card(),"impl",2)
        self.run_to(1)
        self.assertEqual(s.last_changes("demo",self.rid)["files"],["game.lua","unfinished.lua"])

    def test_direct_submit_failure(self):
        with patch.object(self.queue,"submit",side_effect=RuntimeError("offline")):
            self.run_to(1)
        self.assertEqual(self.card()["stage"],"impl")
        self.assertEqual(self.card()["stage_status"],"waiting_input")
        self.assertEqual(self.attempts()[0]["decision"],"pass")
        self.assertEqual(self.attempts()[1]["decision"],"fail")

    def test_new_file_after_impl(self):
        self.run_to(2)
        (self.root/"unexpected.lua").write_text("extra")
        self.queue.next()
        self.assertIn("版本",self.card()["blocked_reason"])

    def test_rename_triggers_both_modules(self):
        file=self.root/"old.lua"
        file.write_text("data")
        for args in (["add","old.lua"],["-c","user.name=Test","-c","user.email=test@example.org","commit","-qm","old"]):
            v.git(self.root,*args)
        folder=self.root/"reports"
        before=v.snapshot(self.root,folder)
        v.git(self.root,"mv","old.lua","new.lua")
        self.assertEqual(v.changes(self.root,folder,before)["files"],["new.lua","old.lua"])

    def test_different_checks_not_stalled(self):
        self.policy["auto_return_on_reject"]=True
        self.rules_for(1)
        self.run_to(3)
        self.rules.write_text(self.rules.read_text().replace('"name": "review"','"name": "other"'))
        self.run_to(2)
        self.assertIn("失败检查已变化",self.card()["blocked_reason"])
        self.assertNotIn("无进展",self.card()["blocked_reason"])
        self.assertEqual(self.card()["stage_status"],"waiting_input")

    def test_client_without_flow_is_manual(self):
        with s.wb_connect() as c:
            c.execute("INSERT OR REPLACE INTO project_meta(board_slug,prefix,scope,created_at) VALUES('demo','DEMO','client',0)")
        self.run_to(3)
        self.assertEqual(self.card()["stage"],"human")
        self.assertFalse(self.queue.items)
        self.assertIn("服务端交接报告",next(self.data.glob("*-review-r1-*.md")).read_text(encoding="utf8"))

    def test_cli_result_diagnostics(self):
        from ai_team_runner import workbuddy_result
        result='{"type":"result","result":"report"}'
        for prefix in ("\ufeff","notice\n",'{"type":"assistant"}\n'):
            self.assertEqual(workbuddy_result(prefix+result)[0],"report")
        cases=["", "unexpected", '{"is_error":true,"result":"secret content"}','{"type":"result"}']
        errors=[]
        for item in cases:
            self.assertFalse(workbuddy_result(item,errors)[0])
        self.assertEqual(len(set(errors)),4)
        self.assertNotIn("secret content",str(errors))

    def test_version_drift(self):
        self.run_to(2)
        (self.root/"game.lua").write_text("return 43")
        self.queue.next()
        self.assertEqual(self.card()["stage_status"], "waiting_input")
        self.assertIn("版本", self.attempts()[-1]["error"])

    def test_missing_tool(self):
        self.rules.write_text('[{"name":"missing","stage":"review","argv":["no-such-exe-xyz"]}]')
        self.run_to(3)
        self.assertIn("未执行", self.card()["blocked_reason"])
        self.assertEqual(json.loads(self.attempts()[-1]["checks"])["calls"], 0)

    def test_startup_recovery(self):
        s.SUBMITTED.discard(self.card()["current_task_id"])
        with s.wb_connect() as c:
            c.execute("UPDATE flow_cards SET stage_status='running'")
        s.recover_interrupted()
        self.queue.next()
        self.assertEqual(self.card()["stage_status"], "waiting_input")
        self.assertEqual(self.attempts()[0]["decision"], "interrupted")

    def test_resume_queue_once(self):
        self.queue.items.clear()
        s.SUBMITTED.discard(self.card()["current_task_id"])
        s.recover_interrupted()
        s.recover_interrupted()
        self.assertEqual(len(self.queue.items), 1)
        self.queue.next()
        self.assertEqual(self.card()["stage"], "impl")

    def test_cancel_queued(self):
        s.cancel_stage("demo", self.card())
        self.queue.next()
        self.assertEqual(self.card()["stage_status"], "blocked")
        self.assertEqual(self.attempts()[0]["decision"], "cancelled")

    def test_isolated(self):
        s.cancel_stage("demo", self.card())
        self.queue.next()
        with s.wb_connect() as c:
            c.execute("INSERT INTO project_checks VALUES('demo',?)",
                      (json.dumps(dict(git=True, isolate=True, strict=False, timeout=10)),))
            c.execute("UPDATE flow_cards SET stage='draft'")
        self.rules_for(0)
        original = self.root / "game.lua"
        original.write_text("dirty user change")
        s.start_flow("demo",self.rid)
        self.run_to(4)
        card = self.card()
        self.assertEqual(card["stage"],"human",card)
        self.assertEqual(original.read_text(),"dirty user change")
        s.publish_card("demo",card)
        self.assertEqual(original.read_text(),"return 42")
        original.write_text("new manual changes")
        with self.assertRaises(ValueError):
            s.publish_card("demo",self.card(),True)
        self.assertEqual(original.read_text(),"new manual changes")
        original.write_text("return 42")
        s.publish_card("demo",self.card(),True)
        self.assertEqual(original.read_text(),"dirty user change")

    def test_stale(self):
        s.create_stage_task("demo", self.card(), "plan", 2)
        self.queue.next()
        self.assertFalse((Path(self.attempts()[0]["archive"])/"plan.md").exists())
        self.assertEqual(self.card()["stage_status"], "queued")

    def test_unparseable(self):
        self.run_to(3)
        with patch.object(s,"stage_report_verdict",return_value={"verdict":"unknown"}):
            self.queue.next()
        self.assertEqual(self.attempts()[-1]["decision"], "invalid")
        self.assertNotEqual(self.card()["stage"], "done")

    def test_inconsistent_pass(self):
        self.run_to(3)
        with patch.object(s, "stage_report_verdict", return_value={"verdict":"pass","blocking":1}):
            self.queue.next()
        self.assertEqual(self.attempts()[-1]["decision"], "invalid")

    def test_human_item_overrides_auto(self):
        self.rules_for(0)
        self.run_to(2)
        (self.data/"stub.py").write_text((self.data/"stub.py").read_text(encoding="utf8").replace(
            "待人工确认: 0", "待人工确认: 1"), encoding="utf8")
        self.run_to(2)
        self.assertEqual(self.card()["stage"], "human")

    def test_strict_missing_test(self):
        with s.wb_connect() as c:
            c.execute("INSERT INTO project_checks VALUES('demo',?)",
                      (json.dumps(dict(git=False, strict=True, timeout=1)),))
        self.run_to(3)
        self.assertIn("没有可用", self.card()["blocked_reason"])
        self.assertEqual(json.loads(self.attempts()[-1]["checks"])["calls"], 0)

    def test_frozen(self):
        self.rules_for(0)
        with patch.dict(s.STAGE_BY_ID["review"],filename="other.md",role="changed"):
            self.run_to(4)
            self.assertEqual(self.card()["stage"],"human")
            self.assertEqual(s.frozen("demo",self.rid)["review"]["filename"],"review.md")
            self.assertTrue((Path(self.attempts()[2]["archive"])/"review.md").is_file())

    def test_preexisting_change(self):
        (self.root/"old.lua").write_text("before")
        (self.root/"unrelated.lua").write_text("other")
        before = v.snapshot(self.root, self.root/"art")
        (self.root/"old.lua").write_text("after")
        d = v.changes(self.root, self.root/"art", before)
        self.assertEqual(d["files"], ["old.lua"])
        self.assertIn("-before", d["diff"])
        self.assertIn("+after", d["diff"])

    def test_compact_report(self):
        import ai_team_runner
        self.assertFalse(ai_team_runner.looks_failed("review", PASS + "余额不足时无法购买")[0])
        self.assertTrue(ai_team_runner.looks_failed("review", "Error: 余额不足")[0])

    def test_path_filter(self):
        rows = v.run_checks(self.root, "verify", {"timeout":1,"git":False}, [
            {"stage":"verify","name":"skip","argv":["not-run"],"paths":["other/*"]}],
            {"files":["a.lua"]}, self.data)
        self.assertEqual(rows[0]["status"],"skip")


if __name__ == "__main__":
    unittest.main()
