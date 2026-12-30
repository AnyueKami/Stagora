"""T01–T11 extensions. Temporary Git and SQLite fixtures only."""

import json, time, unittest
from pathlib import Path
from unittest.mock import patch
import test_studio as fixtures
import reward_game
import assurance as a
import flow_driver as driver
import portfolio as p
import operations as ops
import card_workspace as ws

s = fixtures.s


def register(folder):
    path = folder / "drivers" / "demo.json"
    path.parent.mkdir(exist_ok=True)
    cases = {
        key: dict(
            argv=[
                "{python}",
                "-B",
                str(Path(reward_game.__file__).resolve()),
                "{run}",
                key,
            ],
            expect=reward_game.EXPECTED,
            files=["server.log"],
        )
        for key in ("restart", "duplicate", "fixed")
    }
    cases.update(
        empty=dict(argv=["{python}", "-c", "print('{}')"], expect={"initial": 0}),
        offline=dict(argv=["{python}", "-c", "exit(125)"], expect={"initial": 0}),
        old=dict(
            argv=["{python}", "-c", "print('{\"initial\":0}')"],
            expect={"initial": 0},
            files=["screen.png"],
        ),
    )
    path.write_text(
        json.dumps(dict(schema=1, drivers=dict(lab=dict(version="1", cases=cases))))
    )
    return path


class Portfolio(unittest.TestCase):
    def setUp(self):
        fixtures.Studio.setUp(self)
        self.enterContext(patch.object(s, "OFFLINE_LAB", True))

    state = fixtures.Studio.state
    act = fixtures.Studio.act
    wait = fixtures.Studio.wait

    def spec(self, case):
        doc = a.derive(self.state()[0])
        for x in doc["items"]:
            x["mapping"] = "lab/" + case
        self.act("vFreeze", items=doc["items"], answer="按账号", reason="变更驱动")

    def test_T01(self):
        card = self.state()[0]
        self.assertFalse(a.derive(dict(card, title="调整文字"))["questions"])
        with s.wb_connect() as c:
            c.execute("UPDATE flow_cards SET title='首充领取10金币'")
        doc = a.derive(self.state()[0])
        self.assertIn("RELOGIN", [x["id"] for x in doc["items"]])
        with self.assertRaisesRegex(ValueError, "业务"):
            self.act("vFreeze", items=doc["items"])
        self.act("vFreeze", items=doc["items"], answer="每个账号一次")
        with s.wb_connect() as c:
            self.assertIn("每个账号一次", a.context(c, "demo", self.rid))

    def test_T02_T03_T04(self):
        register(self.data)
        with (
            patch.object(s, "OFFLINE_LAB", False),
            self.assertRaisesRegex(ValueError, "夹具"),
        ):
            self.spec("restart")
        self.spec("restart")
        self.act("launch", plan=fixtures.dag.EXAMPLE)
        card, _ = self.wait()
        self.assertEqual(card["stage"], "human", card["blocked_reason"])

        def matrix():
            with s.wb_connect() as c:
                return a.matrix(s, c, "demo", self.state()[0], True)

        for case in ("restart", "duplicate", "fixed"):
            if case != "restart":
                self.spec(case)
            self.act("vTest")
            m = matrix()
            row = next(iter(m["results"].values()))
            self.assertEqual(row["status"], "通过" if case == "fixed" else "失败", row)
            if case != "fixed":
                with self.assertRaises(ValueError):
                    self.act("vSign", token=m["token"])
                with self.assertRaises(ValueError):
                    s.publish_card("demo", self.state()[0])
            else:
                self.assertEqual(row["actual"], reward_game.EXPECTED)
                self.act("vSign", token=m["token"])
                self.assertTrue(matrix()["signed"])
                with patch.object(a.time, "time", return_value=row["time"] + 86401):
                    self.assertFalse(matrix()["signed"])
                self.assertTrue(matrix()["signed"])
                (Path(row["path"]) / "result.json").write_text("old")
                self.assertFalse(matrix()["signed"])
                with self.assertRaises(ValueError):
                    s.publish_card("demo", self.state()[0])
        self.spec("fixed")
        self.assertTrue(
            all(x["status"] == "无法验证" for x in matrix()["results"].values())
        )
        for name, key, reason in [
            ("missing", "x", "未登记"),
            ("lab", "offline", "环境"),
            ("lab", "empty", "空报告"),
            ("lab", "old", "取证"),
        ]:
            r = driver.execute(self.data, "demo", self.root, name, key, "v1")
            self.assertIn(reason, r["reason"], r)

    def test_T05_T06(self):
        for why, target in [
            ("历史失败", "基线"),
            ("服务未就绪", "环境"),
            ("接口冲突", "集成"),
            ("仅客户端", "交接"),
            ("错误方案", "策划"),
        ]:
            self.assertIn(target, a.diagnose(why))

    def test_T07(self):
        self.act("vRelease", value="lua54", version=0)
        body = dict(
            status="批准",
            release="lua54",
            until=time.time() + 1000,
            text="lua54",
            module="art",
            source="文档",
            mapping="lab/fixed",
        )
        self.act("vLesson", name="Lua", body=body)
        with s.wb_connect() as c:
            self.assertIn("lua54", ops.memory(c, "demo", "art", self.rid, ""))
            self.assertNotIn("lua54", ops.memory(c, "other", "art", self.rid, ""))
        with self.assertRaises(ValueError):
            self.act("vLesson", name="Lua", version=1, body=dict(body, text="lua51"))
        self.act("vRelease", value="lua51", version=1)
        self.act("vScan")
        self.act("vScan")
        with s.wb_connect() as c:
            self.assertNotIn("lua54", ops.memory(c, "demo", "art", self.rid, ""))
            self.assertEqual(len(p.dashboard(c)), 2)

    def test_T08(self):
        self.act("launch", plan=fixtures.dag.EXAMPLE)
        card, g = self.wait()
        contract = dict(
            producer="server",
            consumer="audit",
            version="1",
            fields="coins",
            expects="balance",
            behavior="credit once",
        )
        self.act("vInterface", **contract)
        self.assertEqual(self.state()[1]["nodes"]["audit"]["state"], "question")
        self.act("vInterface", **contract, ruling="coins")
        updated = self.state()[1]["nodes"]
        self.assertEqual(updated["server"]["state"], "waiting")
        self.assertEqual(updated["client"]["run"], g["nodes"]["client"]["run"])

    def test_T09_T10(self):
        other = self.data / "boards" / "other"
        other.mkdir()
        (other / "kanban.db").touch()
        rows = [
            dict(
                id=str(i),
                title="改文字" + str(i),
                deps=[str(1 - i)] if i < 2 else [],
                resources=["port:8899"] if i == 2 else [],
            )
            for i in range(5)
        ]
        for slug in ("demo", "other"):
            with s.wb_connect() as c:
                c.execute(
                    "INSERT INTO project_checks VALUES(?,?)",
                    (slug, json.dumps(dict(isolate=True))),
                )
                ops.save(c, slug, "policy", "settings", 0, dict(project=dict(calls=0)))
            p.action(s, slug, dict(op="vBatch", batch="A", rows=rows, authorized=True))
        p.tick(s)
        with s.wb_connect() as c:
            queue = p.jobs(c)
            self.assertEqual(len(queue), 10)
            self.assertEqual(sum("循环" in x["reason"] for x in queue.values()), 4)
            self.assertEqual(sum("预算" in x["reason"] for x in queue.values()), 6)
            self.assertTrue(p.conflict(*[j for j in queue.values() if j["keys"]]))
            j = next(x for x in queue.values() if x["slug"] == "demo" and x["keys"])
            ops.save(c, "demo", "policy", "settings", 1, dict(project=dict(calls=4)))
        self.act("vControl", target=j["rid"], version=j["rev"], state="取消")
        self.act("vStrategy", version=0, strengthen=True)
        self.act("vStrategy", version=1, strengthen=False)
        self.act("vStrategy", version=2, strengthen=False, rollback=1)
        with patch.object(s, "enqueue_stage", return_value=None):
            p.tick(s)
            s.init_wb_db()
            p.tick(s)
        with s.wb_connect() as c:
            self.assertEqual(
                a.read(c, "demo", "strategy", "current")["strengthen"], True
            )
            self.assertEqual(p.jobs(c)[j["rid"]]["state"], "取消")
            self.assertEqual(
                c.execute("SELECT count(*) FROM flow_attempts").fetchone()[0], 1
            )
            self.assertEqual(p.replay(c, "demo")["A"]["cards"], 5)
            target = next(j["rid"] for j in p.jobs(c).values() if j["stage"] == "plan")
        p.action(
            s,
            "demo",
            dict(
                op="vTime",
                card=target,
                revision=next(
                    x["revision"] for x in self.jobs_now() if x["rid"] == target
                ),
                minutes=12,
            ),
        )
        with s.wb_connect() as c:
            metrics = s.quality.metrics.outcomes(c, "demo")["groups"]["普通 · legacy"]
            self.assertEqual((metrics["humanMinutes"], metrics["timed"]), (12, 1))

    def jobs_now(self):
        with s.wb_connect() as c:
            return list(p.jobs(c).values())

    def test_T11(self):
        fixtures.Studio.test_old_database(self)
        dest = self.data / "clone"
        ws.prepare(self.root, dest)
        (dest / "old.txt").write_text("patch")
        ws.record(dest, self.data, "local:test")
        (self.root / "old.txt").write_text("human")
        with self.assertRaises(ValueError):
            ws.publish(self.root, dest, self.data)
        self.assertEqual((self.root / "old.txt").read_text(), "human")
        (self.root / "old.txt").write_text("local")
        ws.publish(self.root, dest, self.data)
        ws.publish(self.root, dest, self.data, True)
        self.assertEqual((self.root / "old.txt").read_text(), "local")

    def test_browser_adapter(self):
        import os

        path = register(self.data)
        config = json.loads(path.read_text())
        local = Path(os.environ.get("LOCALAPPDATA", ".")) / "ms-playwright"
        binary = next(
            local.glob("chromium_headless_shell-*/**/chrome-headless-shell.exe"), None
        )
        page = self.data / "lab.html"
        page.write_text("""<button onclick="this.textContent='10'">claim</button>""")
        config["drivers"]["lab"]["cases"]["click"] = dict(
            adapter="browser",
            url=page.as_uri(),
            launch=dict(executable_path=str(binary)) if binary else {},
            actions=[dict(click="button")],
            read={"balance": "button"},
            expect={"balance": "10"},
            files=["screen.png"],
        )
        path.write_text(json.dumps(config))
        r = driver.execute(self.data, "demo", self.root, "lab", "click", "1")
        self.assertEqual(r["status"], "通过", r)
        self.assertIn("screen.png", r["seal"])

    def test_T09_parallel(self):
        import shutil
        import test_validation

        other = self.data / "second"
        shutil.copytree(self.root, other)
        shutil.copytree(self.data / "boards" / "demo", self.data / "boards" / "second")
        shutil.copyfile(
            self.data / "checks/demo.json", self.data / "checks/second.json"
        )
        queue = test_validation.Queue()
        self.enterContext(
            patch.multiple(
                s,
                stage_executor=lambda stage: queue,
                project_workdir=lambda slug: str(
                    self.root if slug == "demo" else other
                ),
            )
        )
        for slug in ("demo", "second"):
            with s.wb_connect() as c:
                c.execute(
                    "INSERT INTO project_checks VALUES(?,?)",
                    (
                        slug,
                        json.dumps(
                            dict(isolate=True, git=True, timeout=30, strict=False)
                        ),
                    ),
                )
            p.action(
                s,
                slug,
                dict(
                    op="vBatch",
                    batch="parallel",
                    rows=[
                        dict(
                            id="1", title="wording", priority=5, resources=["port:99"]
                        ),
                        dict(id="2", title="fix"),
                    ],
                    authorized=True,
                ),
            )
            p.tick(s)
        with s.wb_connect() as c:
            items = p.jobs(c)
            self.assertEqual(
                sum(j["stage"] == "plan" for j in items.values()), 2, items
            )
            self.assertTrue(
                any("资源占用" in j.get("reason", "") for j in items.values())
            )
        from concurrent.futures import ThreadPoolExecutor

        while queue.items:
            with ThreadPoolExecutor(2) as pool:
                futures = [
                    pool.submit(queue.next) for _ in range(min(2, len(queue.items)))
                ]
                for f in futures:
                    f.result()
        with s.wb_connect() as c:
            rows = c.execute(
                "SELECT checkout,blocked_reason,stage FROM flow_cards WHERE stage!='draft'"
            ).fetchall()
            self.assertEqual(len(rows), 2)
            for checkout, why, stage in rows:
                self.assertEqual(stage, "human", why)
                self.assertEqual((Path(checkout) / "client.lua").read_text(), "client")
        self.assertFalse((other / "client.lua").exists())
        self.assertFalse((self.root / "client.lua").exists())
        with s.wb_connect() as c:
            self.assertEqual(
                c.execute(
                    "SELECT count(*) FROM flow_attempts WHERE decision='pass'"
                ).fetchone()[0],
                8,
            )
            self.assertEqual(
                sum(
                    j["stage"] == "human" and "port:99" in j["keys"]
                    for j in p.jobs(c).values()
                ),
                1,
            )


class AutoProof(unittest.TestCase):
    def test_repair(self):
        import test_quality as q

        lab = q.Quality()
        lab.setUp()
        self.enterContext(patch.object(s, "OFFLINE_LAB", True))
        self.addCleanup(lab.doCleanups)
        register(lab.data)
        with s.wb_connect() as c:
            c.execute("UPDATE flow_cards SET title='FIRST'")
        doc = a.derive(lab.state()[0])
        lab.act(
            "vFreeze",
            items=[dict(x, mapping="lab/restart") for x in doc["items"]],
            auto=True,
        )
        s.start_flow("demo", lab.rid)
        card, _ = lab.drain()
        self.assertEqual(card["stage"], "human", card["blocked_reason"])
        p.auto_tests(s)
        self.assertEqual(
            lab.state()[0]["stage"], "impl", lab.state()[0]["blocked_reason"]
        )
        with s.wb_connect() as c:
            self.assertEqual(
                c.execute(
                    "SELECT count(*) FROM flow_events WHERE kind='first_return'"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                s.quality.history(c, "demo", lab.rid)[0]["action"], "repair"
            )
