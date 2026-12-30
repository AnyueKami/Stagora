"""End-to-end lab with private Git, CLI and SQLite. Never use the live scheduler."""

import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server as s
import operations as ops
import collaboration_engine as dag
import card_workspace as ws

STUB = """
from pathlib import Path
import sys,json,time,re
def arg(k):return Path(sys.argv[sys.argv.index(k)+1])
text=arg("--brief").read_text(encoding="utf8")
out=arg("--out")
assert out.resolve().is_relative_to(Path.cwd())
result="## 结论：PASS\\n阻塞项: 0\\n待人工确认: 0\\n建议/范围外: 0"
match=re.search(r"当前节点 (\\S+)",text)
if match:
    k=match[1]
    if k.startswith("_reply_"):result="confirmed"
    elif k=="_manager":
        result=%r
    elif k=="client" and "ASKME" in text and "confirmed" not in text:
        result="ASK server: confirm protocol?"
    elif k in ("client","server"):
        time.sleep(.25)
        file="client" if "CONFLICT" in text and "separate" not in text else k
        Path(file+".lua").write_text(k)
    elif k=="audit":
        assert Path("server.lua").exists() and Path("client.lua").exists()
elif out.name=="plan.md":result="AC01 enter game, AC02 reject invalid"
elif out.name=="implementation.md": Path("client.lua").write_text("client")
out.write_text(result,encoding="utf8")
print(json.dumps(dict(ok=True,usage=dict(input_tokens=50,output_tokens=10,cached_input_tokens=15))))
""" % json.dumps(dag.EXAMPLE, ensure_ascii=False)


class Studio(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = d = Path(temp.name).resolve()
        root = self.root = d / "game"
        root.mkdir()
        ws.git(root, "init", "-q")
        ws.git(
            root,
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.org",
            "commit",
            "--allow-empty",
            "-qm",
            "base",
        )
        (root / "old.txt").write_text("local")
        (d / "stub.py").write_text(STUB, encoding="utf8")
        (d / "checks").mkdir()
        (d / "checks/demo.json").write_text(
            json.dumps(
                [
                    dict(
                        stage=k,
                        name=k,
                        argv=[
                            "{python}",
                            "-c",
                            "from pathlib import Path;assert Path('client.lua').read_text()=='client';print('AC01 AC02 ok')",
                        ],
                    )
                    for k in ("review", "verify")
                ]
            )
        )
        board = d / "boards" / "demo"
        board.mkdir(parents=True)
        with ops.connect(board / "kanban.db") as c:
            c.executescript(
                "CREATE TABLE tasks(id,status,result,title,body,created_at,completed_at); CREATE TABLE task_events(id,kind,payload,task_id);"
            )
        self.enterContext(
            patch.multiple(
                s,
                DATA_DIR=d,
                WB_DB=d / "workbench.db",
                TMP_DIR=d,
                BOARDS_DIR=d / "boards",
                SUBMITTED=set(),
                AI_TEAM_RUNNER=d / "stub.py",
                project_workdir=lambda slug: str(root),
                role_model_options=lambda role: ["mock", "backup"],
                resolve_stage_agent=lambda *a: {
                    "id": "docs",
                    "runtime": {"kind": "local", "role": "docs"},
                },
                maybe_dispatch=lambda *a: None,
                load_ai_team_config=lambda: {"enabled": True},
                load_flow_policy=lambda: dict(s.DEFAULT_FLOW_POLICY),
                stage_runtime=lambda *a: {},
                ai_team_bound=lambda: False,
            )
        )
        s.init_wb_db()
        s.init_wb_db()
        self.rid = s.create_business_card("demo", "demo", "test", "art", "normal")[0]

    def state(self):
        with s.wb_connect() as c:
            return dag.load(c, "demo", self.rid)

    def act(self, op, **kw):
        with s.FLOW_LOCK:
            return dag.action(
                s,
                "demo",
                dict(op=op, card=self.rid, revision=self.state()[0]["revision"], **kw),
            )

    def wait(self):
        for i in range(900):
            card, g = self.state()
            if not any(n["state"] == "running" for n in g["nodes"].values()):
                with s.FLOW_LOCK:
                    dag.tick(s)
                    card, g = self.state()
                    if not any(n["state"] == "running" for n in g["nodes"].values()):
                        return card, g
            time.sleep(0.08)
        self.fail(self.state())

    def test_parallel(self):
        self.act("manager")
        card, g = self.wait()
        self.assertIn("proposal", g, g)
        plan = g["proposal"]
        plan["nodes"][0]["task"] = "ASKME"
        plan["nodes"][1]["task"] = "CONFLICT"
        self.act("launch", plan=plan)
        card, g = self.wait()
        nodes = g["nodes"]
        self.assertEqual(nodes["client"]["state"], "question", nodes)
        self.assertEqual(nodes["server"]["state"], "passed")
        self.assertEqual(nodes["audit"]["state"], "waiting")
        self.act("answer", key="client", text="confirmed")
        card, g = self.wait()
        self.assertIn("冲突", g["nodes"]["audit"]["reason"], g)
        self.assertFalse((self.root / "client.lua").exists())
        with self.assertRaises(ValueError):
            s.publish_card("demo", card)
        self.act("retry", key="server", text="separate")
        card, g = self.wait()
        self.assertEqual(card["stage"], "human", g)
        s.publish_card("demo", card)
        self.assertEqual((self.root / "client.lua").read_text(), "client")
        self.assertEqual((self.root / "old.txt").read_text(), "local")
        card, g = self.state()
        self.assertTrue(dag.view(s, "demo", self.rid, True)["space"])
        s.publish_card("demo", card, True)
        self.assertFalse((self.root / "client.lua").exists())

    def test_budget(self):
        self.act(
            "save",
            kind="policy",
            name="settings",
            body={"cards": {self.rid: {"calls": 0}}},
        )
        self.act("launch", plan=dag.EXAMPLE)
        card, g = self.wait()
        self.assertIn("预算", card["blocked_reason"], g)
        self.assertEqual(dag.view(s, "demo", self.rid)["stats"]["total"]["calls"], 0)

    def test_memory(self):
        self.act(
            "save",
            kind="memory",
            name="style",
            body=dict(source="manual", module="art", text="abc"),
        )
        with s.wb_connect() as c:
            self.assertIn("abc", ops.memory(c, "demo", "art", self.rid, ""))
            self.assertFalse(ops.memory(c, "demo", "code", self.rid, ""))
            self.assertFalse(ops.memory(c, "other", "art", self.rid, ""))
        self.act(
            "save",
            kind="memory",
            name="style",
            version=1,
            body=dict(source="manual", invalid=True, text="abc"),
        )
        with s.wb_connect() as c:
            self.assertFalse(ops.memory(c, "demo", "art", self.rid, ""))

    def test_limits(self):
        with ops.exclusive(s.WB_DB):
            with self.assertRaises(ValueError):
                ops.exclusive(s.WB_DB)
        with self.assertRaises(ValueError):
            dag.validate_action(self.state()[0], "start", dict(revision=22))
        self.assertIsNone(ops.cost({}, [1, 1, 1]))
        self.assertAlmostEqual(
            ops.cost(
                dict(
                    usage=dict(
                        input_tokens=100, output_tokens=20, cached_input_tokens=50
                    )
                ),
                [1, 2, 0.5],
            ),
            0.000115,
        )
        for dep in ("audit", "unknown"):
            plan = json.loads(json.dumps(dag.EXAMPLE))
            plan["nodes"][0]["deps"] = [dep]
            with self.assertRaises(ValueError):
                dag.validate(plan)

    def test_native(self):
        ids = iter(("t_111111111111", "t_222222222222"))

        def create(*args, **kwargs):
            nid = next(ids)
            with ops.connect(s.BOARDS_DIR / "demo/kanban.db") as c:
                c.execute(
                    "INSERT INTO tasks(id,status,result) VALUES(?,?,?)",
                    (nid, "ready", ""),
                )
            return 0, json.dumps(dict(id=nid))

        with (
            patch.object(s, "run_hermes", create),
            patch.object(s, "resolve_stage_agent", lambda *a: {"id": "mock"}),
        ):
            nid = s.start_flow("demo", self.rid, False)["native_task_id"]
            folder = s.BOARDS_DIR / "demo/attachments" / nid
            folder.mkdir(parents=True)
            (folder / "plan.md").write_text("AC01")
            with ops.connect(s.BOARDS_DIR / "demo/kanban.db") as c:
                c.execute("UPDATE tasks SET status='running'")
            s.flow_tick()
            self.assertEqual(self.state()[0]["stage_status"], "running")
            with ops.connect(s.BOARDS_DIR / "demo/kanban.db") as c:
                c.execute("UPDATE tasks SET status='done'")
            s.flow_tick()
            self.assertEqual(self.state()[0]["stage"], "impl", self.state())
            with ops.connect(s.BOARDS_DIR / "demo/kanban.db") as c:
                c.execute("UPDATE tasks SET status='failed'")
            s.flow_tick()
            self.assertIn("failed", self.state()[0]["blocked_reason"])

    def test_consult(self):
        plan = json.loads(json.dumps(dag.EXAMPLE))
        plan["nodes"][0]["task"] = "ASKME"
        self.act("launch", plan=plan)
        card, g = self.wait()
        self.assertEqual(g["nodes"]["client"]["to"], "server")
        self.act("consult", key="client")
        card, g = self.wait()
        self.assertEqual(card["stage"], "human", g)
        self.assertEqual(g["nodes"]["client"]["round"], 2)
        self.assertEqual(g["nodes"]["server"]["round"], 1)

    def test_recovery_and_cleanup(self):
        self.act("launch", plan=dag.EXAMPLE)
        card, g = self.wait()
        self.assertEqual(card["stage"], "human", g)
        with patch.object(dag, "finish_publication", side_effect=OSError("db")):
            with self.assertRaises(OSError):
                s.publish_card("demo", card)
        dag.recover(s)
        card, g = self.state()
        self.assertEqual(card["publication"], "applied")
        path = Path(g["nodes"]["server"]["path"])
        (path / "private.txt").write_text("manual")
        preview = dag.view(s, "demo", self.rid, True)["space"]
        self.assertTrue(next(x["reason"] for x in preview if x["path"] == str(path)))
        safe = next(x for x in preview if not x["reason"])
        with self.assertRaises(ValueError):
            self.act("clean", run=safe["run"], confirm=str(self.root))
        self.act("clean", run=safe["run"], confirm=safe["path"])
        self.assertFalse(Path(safe["path"]).exists())
        s.publish_card("demo", card, True)
        self.assertEqual((path / "private.txt").read_text(), "manual")

    def test_restart_graph(self):
        with patch.object(s, "stage_executor") as pool:
            self.act("launch", plan=dag.EXAMPLE)
            self.act("pause")
            dag.recover(s)
            card, g = self.state()
            self.assertEqual(g["nodes"]["_base"]["state"], "failed")
            self.assertTrue(card["paused"])
            self.assertEqual(pool.return_value.submit.call_count, 1)
            self.act("retry", key="_base")
            self.act("cancel")
            self.assertEqual(self.state()[1]["nodes"]["_base"]["state"], "cancelled")

    def test_historical(self):
        import validation

        rule = dict(
            name="existing",
            stage="review",
            baseline=True,
            argv=["{python}", "-c", "import sys;print('failure');sys.exit(1)"],
        )
        cfg = {"git": False, "timeout": 10}
        baseline = validation.before_changes(self.root, cfg, [rule], self.data, None)
        r = validation.run_checks(
            self.root, "review", cfg, [rule], dict(baseline=baseline), self.data
        )
        self.assertEqual(r[0]["origin"], "历史失败")
        self.assertEqual(r[0]["status"], "fail")
        rule["argv"][-1] = rule["argv"][-1].replace("failure", "regression")
        r = validation.run_checks(
            self.root, "review", cfg, [rule], dict(baseline=baseline), self.data
        )
        self.assertEqual(r[0]["origin"], "新增或变化")

    def test_usage(self):
        import ai_team_runner

        output, u = ai_team_runner.workbuddy_result(
            json.dumps(
                dict(
                    result="answer",
                    usage=dict(
                        input_tokens=50, output_tokens=20, cache_read_input_tokens=10
                    ),
                )
            )
        )
        self.assertEqual(output, "answer")
        self.assertEqual(ops.usage(dict(usage=u))["tokens"], 80)
        self.assertNotIn("abc", ops.clean("Authorization: Bearer abc"))
        self.assertNotIn("abc", ops.clean("CODEBUDDY_API_KEY=abc"))
        self.act(
            "save",
            kind="policy",
            name="settings",
            body=dict(
                auto=True,
                prices={"backup": [0.1, 0.2, 0.1]},
                project=dict(cost=1, reserve=1),
            ),
        )
        with s.wb_connect() as c:
            self.assertEqual(
                ops.select_model(c, "demo", "docs", ["mock", "backup"]), "backup"
            )
            self.assertEqual(
                ops.select_model(c, "demo", "docs", ["mock", "backup"], "mock"), "mock"
            )
            with self.assertRaises(ValueError):
                ops.guard(c, "demo", self.rid, "mock")
            ops.guard(c, "demo", self.rid, "backup")

    def test_concurrent_start(self):
        def start(_):
            with s.FLOW_LOCK:
                try:
                    return s.start_flow("demo", self.rid)["ok"]
                except ValueError:
                    return False

        with (
            patch.object(s, "stage_executor") as pool,
            ThreadPoolExecutor(4) as threads,
        ):
            self.assertEqual(sum(threads.map(start, range(6))), 1)
            self.assertEqual(pool.return_value.submit.call_count, 1)
            card, g = self.state()
            with s.wb_connect() as c:
                c.execute("UPDATE flow_cards SET paused=1")
            with self.assertRaises(ValueError):
                s.create_stage_task("demo", card, "impl", 1)

    def test_atomic(self):
        path = self.data / "settings.json"
        path.write_text("before")
        with patch("pathlib.Path.replace", side_effect=PermissionError("busy")):
            with self.assertRaises(PermissionError):
                ops.atomic(path, "after")
        self.assertEqual(path.read_text(), "before")

    def test_unavailable_proof(self):
        import validation

        rules = [
            dict(
                name="launch",
                stage="verify",
                argv=["{python}", "-c", "print('AC01')"],
                evidence=["proof-login.png"],
            )
        ]
        rows = validation.run_checks(
            self.root, "verify", dict(timeout=10), rules, {}, self.data
        )
        self.assertEqual(rows[0]["status"], "unavailable")
        self.assertEqual(validation.coverage(["AC01"], rows)["AC01"], "待人工")

    def test_old_database(self):
        import backup

        old = self.data / "old"
        old.mkdir()
        with ops.connect(old / "workbench.db") as c:
            c.executescript("""
              CREATE TABLE flow_cards(board_slug TEXT,root_task_id TEXT,stage TEXT,stage_status TEXT,round INTEGER,updated_at INTEGER,current_task_id TEXT, PRIMARY KEY(board_slug,root_task_id));
              INSERT INTO flow_cards VALUES('demo','original','human','waiting_human',1,0,NULL);
              CREATE TABLE issue_meta(board_slug,task_id,issue_key);
              CREATE TABLE project_meta(board_slug,workdir);
              CREATE TABLE flow_attempts(id,board_slug,root_task_id);
            """)
        target = self.data / "recovered"
        backup.snapshot(old, self.data / "boards", self.data / "backup")
        backup.restore(self.data / "backup", target, True)
        with patch.object(s, "WB_DB", target / "data/workbench.db"):
            s.init_wb_db()
            s.init_wb_db()
            with s.wb_connect() as c:
                card, _ = dag.load(c, "demo", "original")
                self.assertEqual(card["stage"], "human")
                self.assertEqual(card["checkout"], "")

    def test_lua_clients(self):
        import validation

        for version in ("51", "54"):
            try:
                __import__("lupa.lua" + version)
            except ImportError:
                self.skipTest("lupa not installed")
            (self.root / "client.lua").write_text("return function(x) return x+1 end")
            r = validation.run_checks(
                self.root,
                "review",
                dict(timeout=10, git=False),
                [dict(name="Lua", stage="review", lua=version)],
                dict(files=["client.lua"]),
                self.data,
            )
            self.assertEqual(r[0]["status"], "pass")
            (self.root / "client.lua").write_text("local = broken")
            r = validation.run_checks(
                self.root,
                "review",
                dict(timeout=10, git=False),
                [dict(name="Lua", stage="review", lua=version)],
                dict(files=["client.lua"]),
                self.data,
            )
            self.assertEqual(r[0]["status"], "fail")

    def test_template_version_and_shared(self):
        self.act("save", kind="template", name="example", body=dag.EXAMPLE)
        with self.assertRaises(ValueError):
            self.act("save", kind="template", name="example", body=dag.EXAMPLE)
        self.act("save", kind="template", name="example", version=1, body=dag.EXAMPLE)
        with self.assertRaises(ValueError):
            self.act("save", kind="shared", name="loot", body=dict(text="private"))
        self.act(
            "save",
            kind="shared",
            name="loot",
            body=dict(confirmed=True, text="check repeated collection"),
        )
        with s.wb_connect() as c:
            self.assertEqual(
                len(ops.resources(c, "demo", True)["template"]["example"]), 2
            )
            self.assertIn("collection", ops.memory(c, "next", "art", "abc", "loot"))
            self.assertFalse(ops.memory(c, "next", "art", "abc", "unrelated"))

    def test_reasonix_usage(self):
        from ai_team_runner import reasonix_result
        raw = dict(input_tokens=102886, output_tokens=371, cache_read_input_tokens=98560,
                   cache_creation_input_tokens=4326, requests=2)
        def parse(**kw):
            text, usage = reasonix_result(json.dumps(dict(result="ok", usage={**raw, **kw})))
            self.assertEqual(text, "ok")
            return ops.usage(dict(usage=usage))
        e = parse()
        self.assertEqual(e["tokens"], 103257)
        self.assertEqual(e["usage"]["cached_input_tokens"], 98560)
        self.assertEqual(e["usage"]["requests"], 2)
        self.assertAlmostEqual(ops.cost(e, [2, 4, 1]), (4326*2 + 371*4 + 98560)/1e6)
        for fields in (dict(input_tokens=True), dict(cache_creation_input_tokens=-1),
                       dict(total_tokens=206143), dict(cached_input_tokens=100),
                       dict(cache_read_input_tokens=102887)):
            self.assertEqual(parse(**fields), {})

    def test_token_hold(self):
        for bad in (dict(tokens=100), dict(max_steps=0), dict(tokens=1.5, token_reserve=1)):
            with self.assertRaises(ValueError):
                ops.validate_policy(dict(project=bad))
        self.act("save", kind="policy", name="settings",
                 body=dict(project=dict(max_steps=60), cards={self.rid:dict(tokens=120, token_reserve=60, max_steps=19)}))
        with s.wb_connect() as c:
            self.assertEqual(ops.runner_limits(c, "demo", self.rid, dict(role="code")), ["--max-steps", "19"])
            c.execute("""INSERT INTO flow_attempts(board_slug,root_task_id,stage,round,native_task_id,agent,model,created_at,checks)
                      VALUES('demo',?,'review',1,'local:reserve','docs','mock',?,?)""",
                      (self.rid, int(time.time()), json.dumps(dict(calls=1))))
            ops.guard(c, "demo", self.rid, "mock")
            with self.assertRaisesRegex(ValueError, "Token"):
                ops.guard(c, "demo", self.rid, "mock", count=2)
            c.execute("UPDATE flow_attempts SET ended_at=?", (int(time.time()),))
            with self.assertRaisesRegex(ValueError, "未知"):
                ops.guard(c, "demo", self.rid, "mock")
            c.execute("UPDATE flow_attempts SET checks=?", (json.dumps(dict(calls=1, tokens=61)),))
            with self.assertRaisesRegex(ValueError, "预留"):
                ops.guard(c, "demo", self.rid, "mock")

    def test_step_defaults(self):
        with s.wb_connect() as c:
            for retry, steps in ((False, 80), (True, 32)):
                e = dict(role="code")
                self.assertEqual(ops.runner_limits(c, "demo", self.rid, e, retry), ["--max-steps", str(steps)])
                self.assertEqual(e["max_steps"], steps)
            self.assertFalse(ops.runner_limits(c, "demo", self.rid, dict(role="docs")))

    def test_cost_hold(self):
        self.act(
            "save",
            kind="policy",
            name="settings",
            body=dict(prices={"mock": [1, 1, 0.5]}, project=dict(cost=1, reserve=0.7)),
        )
        with s.wb_connect() as c:
            c.execute(
                """INSERT INTO flow_attempts(board_slug,root_task_id,stage,round,native_task_id,agent,model,created_at,checks)
                      VALUES('demo',?,'review',1,'local:reserve','docs','mock',?,?)""",
                (self.rid, int(time.time()), json.dumps(dict(calls=1))),
            )
            with self.assertRaises(ValueError):
                ops.guard(c, "demo", self.rid, "mock")
            c.execute("UPDATE flow_attempts SET ended_at=?", (int(time.time()),))
            with self.assertRaises(ValueError):
                ops.guard(c, "demo", self.rid, "mock")

    def test_submit_failure(self):
        with patch.object(s, "stage_executor") as pool:
            pool.return_value.submit.side_effect = RuntimeError("executor offline")
            self.act("launch", plan=dag.EXAMPLE)
            card, g = self.state()
            self.assertEqual(card["stage_status"], "blocked")
            self.assertIn("executor offline", card["blocked_reason"])
            self.assertIn("_base", g["nodes"]["audit"]["reason"])

    def test_manager_timeout(self):
        with patch.object(s, "stage_executor"):
            self.act("launch", plan=dag.EXAMPLE)
            with s.wb_connect() as c:
                card, g = dag.load(c, "demo", self.rid)
                g["nodes"]["client"].update(
                    state="question", to="server", deadline=1, reason="protocol"
                )
                dag.store(c, card, g, "test")
            dag.tick(s)
            self.assertEqual(self.state()[1]["nodes"]["client"]["to"], "human")
            with self.assertRaises(ValueError):
                self.act("consult", key="client")

    def test_reasonix_adapter(self):
        import ai_team_runner as adapter
        import contextlib
        import io
        import subprocess
        brief = self.root / "brief"
        brief.write_text("offline")
        out = self.root / "result.md"
        stream = io.StringIO()
        model = adapter.ROLE_MODEL["code"]
        response = dict(result="ok", usage=dict(input_tokens=100, output_tokens=4,
                        cache_read_input_tokens=90, cache_creation_input_tokens=10))
        with (
            patch.object(adapter, "reasonix_cli", return_value=brief),
            patch.object(adapter, "find_codex_bin_dir", return_value=None),
            patch.object(adapter, "build_env", return_value={}),
            patch.object(sys, "argv", ["test", "--role", "code", "--project", str(self.root),
                                     "--brief", str(brief), "--out", str(out), "--max-steps", "17"]),
            patch("subprocess.check_output", return_value=json.dumps(dict(config=dict(default_model=model))).encode()),
            patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, json.dumps(response), "")) as cli,
            contextlib.redirect_stdout(stream),
        ):
            self.assertEqual(adapter.main(), 0)
        self.assertEqual(cli.call_args.args[0][1:5], ["run", "-p", "--max-steps", "17"])
        self.assertEqual(ops.usage(json.loads(stream.getvalue()))["tokens"], 104)
        self.assertEqual(out.read_text().strip(), "ok")

    def test_codex_adapter(self):
        import ai_team_runner as adapter
        import contextlib
        import io
        import subprocess

        out = self.root / "response.md"
        brief = self.root / "prompt"
        brief.write_text("offline")
        stream = io.StringIO()
        events = [
            {"type": "item.completed", "item": {"type": "reasoning", "text": "ignore"}},
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "AC01 result"},
            },
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 60,
                    "output_tokens": 5,
                    "cached_input_tokens": 12,
                },
            },
        ]
        proc = subprocess.CompletedProcess(
            [], 0, "\n".join(map(json.dumps, events)), ""
        )
        with (
            patch.object(adapter, "TEAM_PY", brief),
            patch.object(adapter, "find_codex_bin_dir", return_value=self.data),
            patch.object(adapter, "build_env", return_value={}),
            patch.object(
                sys,
                "argv",
                [
                    "test",
                    "--role",
                    "docs",
                    "--project",
                    str(self.root),
                    "--brief",
                    str(brief),
                    "--out",
                    str(out),
                ],
            ),
            patch("subprocess.run", return_value=proc),
            contextlib.redirect_stdout(stream),
        ):
            self.assertEqual(adapter.main(), 0)
        self.assertEqual(out.read_text().strip(), "AC01 result")
        self.assertEqual(ops.usage(json.loads(stream.getvalue()))["tokens"], 65)

    def test_negative_and_chinese_criteria(self):
        import validation

        ids = validation.criteria("验收AC01首次，AC02重复")
        self.assertEqual(ids, ["AC01", "AC02"])
        result = validation.coverage(
            ids,
            [
                dict(status="pass", observed="AC01 skipped", name="flow"),
                dict(status="pass", observed="AC02 ok", name="second"),
            ],
        )
        self.assertEqual(result, {"AC01": "待人工", "AC02": "second"})

    def test_manager_invalid_manual_recovery(self):
        (self.data / "stub.py").write_text("raise ValueError('unavailable')")
        self.act("manager")
        _, g = self.wait()
        self.assertEqual(g["nodes"]["_manager"]["state"], "failed")
        with patch.object(s, "stage_executor"):
            self.act("launch", plan=dag.EXAMPLE)
            self.assertIn("client", self.state()[1]["nodes"])

    def test_native_full_handoff(self):
        import native_dispatch

        path = s.BOARDS_DIR / "demo/kanban.db"
        with ops.connect(path) as c:
            c.execute("ALTER TABLE tasks ADD COLUMN idempotency_key")
        created = []

        def create(args, timeout):
            nid = f"t_{len(created):012d}"
            key = args[args.index("--idempotency-key") + 1]
            if created:
                self.assertEqual(args[args.index("--parent") + 1], created[-1])
            with ops.connect(path) as c:
                c.execute(
                    "INSERT INTO tasks(id,status,idempotency_key) VALUES(?,?,?)",
                    (nid, "ready", key),
                )
            created.append(nid)
            return 124, "timeout after insert"

        with (
            patch.object(s, "run_hermes", create),
            patch.object(s, "load_ai_team_config", return_value={"enabled": False}),
            patch.object(
                s,
                "resolve_stage_agent",
                return_value={"id": "default", "hermes_profile": "default"},
            ),
        ):
            with patch.object(native_dispatch, "finish", side_effect=OSError("crash")):
                with self.assertRaises(OSError):
                    s.start_flow("demo", self.rid, False)
            with self.assertRaises(ValueError):
                s.start_flow("demo", self.rid, False)
            native_dispatch.recover(s)
            native_dispatch.recover(s)
            for stage in s.STAGE_IDS:
                card, _ = self.state()
                self.assertEqual(card["stage"], stage, card)
                nid = created[-1]
                folder = s.BOARDS_DIR / "demo/attachments" / nid
                folder.mkdir(parents=True)
                (folder / s.STAGE_BY_ID[stage]["filename"]).write_text(
                    "## 结论：PASS\n阻塞项: 0\n待人工确认: 0\n建议/范围外: 0",
                    encoding="utf8",
                )
                with ops.connect(path) as c:
                    c.execute(
                        "UPDATE tasks SET status='done',result='ok' WHERE id=?", (nid,)
                    )
                s.flow_tick()
                s.advance_stage("demo", card, {"result": "late"})
        self.assertEqual(len(created), 4)
        self.assertEqual(self.state()[0]["stage"], "human", self.state())
        with s.wb_connect() as c:
            total = ops.report(c, "demo")["total"]
            self.assertEqual(total["calls"], 4)
            self.assertEqual(total["known"], 0)
            self.assertEqual(total["active"], 0)

    def test_native_token_guard(self):
        self.act("save", kind="policy", name="settings", body=dict(project=dict(tokens=5000, token_reserve=100)))
        with patch.object(s, "run_hermes") as cli, patch.object(s, "resolve_stage_agent", return_value={"id":"default"}):
            with self.assertRaisesRegex(ValueError, "Token"):
                s.start_flow("demo", self.rid)
            cli.assert_not_called()

    def test_native_cost_guard(self):
        self.act(
            "save",
            kind="policy",
            name="settings",
            body=dict(project=dict(cost=2, reserve=1)),
        )
        with (
            patch.object(s, "run_hermes") as cli,
            patch.object(s, "resolve_stage_agent", return_value={"id": "default"}),
        ):
            with self.assertRaisesRegex(ValueError, "预算"):
                s.start_flow("demo", self.rid)
            cli.assert_not_called()

    def test_catalog_form_concurrency(self):
        import validation as v

        def view():
            return v.rule_view(v.catalog(self.data, "demo"))

        initial = view()
        edits = [
            {"name": "review", "paths": ["*.lua"]},
            {"name": "verify", "covers": ["AC01"]},
        ]
        self.act("rules", version=initial["version"], edits=edits)
        now = view()
        self.assertEqual(now["rules"][1]["covers"], ["AC01"])
        with self.assertRaisesRegex(ValueError, "刷新"):
            self.act("rules", version=initial["version"], edits=edits)
        edits[0]["argv"] = ["other"]
        with self.assertRaises(ValueError):
            self.act("rules", version=now["version"], edits=edits)
        self.assertEqual(view(), now)

    def test_unusable_flow_outputs(self):
        import validation as v

        for text in (
            "AC01",
            "FAIL AC01",
            "AC01 未通过",
            "AC01 not tested",
            "AC01 failed" + "." * 500,
            "PASS",
        ):
            rule = dict(
                name="check",
                stage="verify",
                argv=["{python}", "-X", "utf8", "-c", f"print({text!r})"],
                covers=["AC01"],
            )
            rows = v.run_checks(
                self.root, "verify", dict(timeout=10), [rule], {}, self.data
            )
            self.assertEqual(v.coverage(["AC01"], rows), {"AC01": "待人工"}, text)
        for text in ("结论：not PASS", "结论：PASS / FAIL", "结论：无法通过"):
            self.assertNotEqual(s.verdict_from_report(text)["verdict"], "pass")

    def test_review_cannot_modify(self):
        (self.data / "stub.py").write_text(
            STUB.replace(
                'elif k=="audit":', 'elif k=="audit":\n        Path("extra").touch()'
            ),
            encoding="utf8",
        )
        self.act("launch", plan=dag.EXAMPLE)
        card, g = self.wait()
        self.assertIn("不允许修改", card["blocked_reason"])
        self.assertEqual(g["nodes"]["_join"]["state"], "waiting")

    def test_known_and_unknown_usage(self):
        self.assertEqual(
            ops.usage(dict(usage=dict(input_tokens=0, output_tokens=0)))["tokens"], 0
        )
        self.assertFalse(
            ops.usage(
                dict(usage=dict(input_tokens=1, output_tokens=1, cached_input_tokens=2))
            )
        )
        self.assertFalse(
            ops.usage(
                dict(usage=dict(input_tokens=1, output_tokens=1, total_tokens=10))
            )
        )
        with self.assertRaises(ValueError):
            ops.validate_policy({"project": {"calls": 1.5}})

    def test_structured_cli(self):
        import ai_team_runner as a

        model = a.ROLE_MODEL["code"]
        with patch(
            "subprocess.check_output",
            return_value=json.dumps(
                dict(config=dict(default_model="provider/" + model))
            ).encode(),
        ):
            cmd = a.structured_command("code", "mock", model, "开发", self.root, {})
            self.assertEqual(cmd[1:5], ["run", "-p", "--max-steps", "80"])
            self.assertIn("--output-format", cmd)
            self.assertIn("provider/" + model, cmd)
            with self.assertRaises(ValueError):
                a.structured_command("code", "mock", "other", "开发", self.root, {})
        with patch("subprocess.check_output", return_value=b"other\n"):
            with self.assertRaises(ValueError):
                a.structured_command(
                    "review", "mock", a.ROLE_MODEL["review"], "test", self.root, {}
                )
        events = [
            dict(type="text", part=dict(text="result")),
            dict(
                type="step_finish",
                part=dict(
                    reason="stop",
                    tokens=dict(input=10, output=3, cache=dict(read=5, write=1)),
                ),
            ),
        ]
        raw = "\n".join(map(json.dumps, events))
        text, u = a.stream_result("review", raw)
        self.assertEqual(text, "result")
        self.assertEqual(ops.usage(dict(usage=u))["tokens"], 19)
        self.assertFalse(a.stream_result("review", raw + '\n{"type":"error"}')[0])
        self.assertFalse(
            a.stream_result(
                "docs",
                json.dumps(
                    dict(
                        type="item.completed",
                        item=dict(type="agent_message", text="partial"),
                    )
                ),
            )[0]
        )
        self.assertFalse(a.workbuddy_result('{"is_error":true,"result":"PASS"}')[0])

    def test_disk_guard_dirty(self):
        import shutil

        usage = shutil.disk_usage(self.root)
        (self.root / "large").write_bytes(b"x" * 2048)
        with patch.object(
            shutil, "disk_usage", return_value=usage._replace(free=64 * 1024**2 + 4096)
        ):
            with self.assertRaisesRegex(ValueError, "空间不足"):
                ws.capacity(self.root, 3)

    def test_client_scope_keeps_server_handoff(self):
        with s.wb_connect() as c:
            c.execute("INSERT OR REPLACE INTO project_meta(board_slug,prefix,description,workdir,scope,scope_note,created_at) VALUES('demo','DEMO','',?, 'client','只改客户端',?)",(str(self.root),int(time.time())))
        self.assertIn("不得修改",s.scope_block("demo"))
        prompt=s.build_ai_team_stage_prompt("demo",self.rid,"impl",s.STAGE_BY_ID["impl"],{"role":"客户端"},"PVE联调","AC01",{"issue_key":"DEMO-1","module":"客户端"},str(self.root),[],1,1,"")[0]
        self.assertIn("服务端交接",prompt)
        self.assertEqual(s.scope_violation("demo",["client/ui.lua","server/battle.go"]),["server/battle.go"])
