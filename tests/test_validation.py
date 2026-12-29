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
            AI_TEAM_RUNNER=runner, project_workdir=lambda slug: str(root),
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

    def test_validated_auto_completion(self):
        self.rules_for(0)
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
        s.recover_interrupted()
        self.queue.next()
        self.assertEqual(self.card()["stage_status"], "waiting_input")
        self.assertEqual(self.attempts()[0]["decision"], "interrupted")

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
