"""Exercise the real HTTP UI against a temporary local project and mock CLI."""

import sys
import threading
from unittest.mock import patch
from test_studio import Studio, s


class DemoHandler(s.Handler):
    def api_get(self, path, query):
        if path == "/api/health":
            self.json(
                dict(
                    ok=True,
                    phase=8,
                    demo=True,
                    columns=s.COLUMNS,
                    stages=s.STAGE_DEFS,
                    profiles=[],
                    boards=1,
                    gateway={"webapp_ok": False},
                )
            )
            return
        if path == "/api/ai-team/status":
            self.json(dict(ok=True, ready=True, members=[], enabled=True))
            return
        if path == "/api/fs":
            raise ValueError("演示环境不浏览本机目录")
        return super().api_get(path, query)

    def api_post(self, path, data):
        if not path.startswith("/api/boards/demo/") or not (
            path.endswith(("/studio", "/issues", "/checks")) or "/flow/" in path
        ):
            raise ValueError("演示环境只开放任务和协作操作")
        return super().api_post(path, data)

    def api_patch(self, *args):
        raise ValueError("演示环境不修改项目设置")


def run():
    lab = Studio()
    lab.setUp()
    d = lab.data
    from test_portfolio import register
    register(d)
    import json
    from pathlib import Path

    with s.wb_connect() as c:
        c.execute(
            "UPDATE flow_cards SET title=?,body=?,module='客户端'",
            ("训练营 · 领取奖励", "AC01 首次领取显示 10 枚金币。AC02 重复领取被拒绝。"),
        )
        c.execute("UPDATE issue_meta SET module='客户端'")
    rules = d / "checks/demo.json"
    entries = json.loads(rules.read_text())
    entries[1].update(
        argv=["{python}", "-B", str(Path(__file__).with_name("local_flow.py").resolve()), "{evidence}"],
        evidence=["proof-reward.log", "proof-reward.png"],
    )
    rules.write_text(json.dumps(entries))
    try:
        with (
            patch.multiple(
                s,
                OFFLINE_LAB=True,
                AGENTS_JSON=d / "agents.json",
                AI_TEAM_JSON=d / "ai-team.json",
                LOGS_DIR=d,
                FLOW_POLICY_JSON=d / "flow-policy.json",
                MODULES_JSON=d / "modules.json",
                HERMES_HOME=d,
                SCAN_CACHE_FILE=d / "agent-scan.json",
                ai_team_status=lambda **kw: dict(members=[], ok=True),
                credential_status=lambda *a: {},
                FLOW_TEMPLATES_JSON=d / "flow-templates.json",
                HERMES_EXE=None,
                archived_boards=lambda: [],
                run_hermes=lambda *a, **kw: (1, "offline"),
                refresh_scan_async=lambda *a, **kw: False,
                load_ai_team_config=lambda: dict(enabled=True, role_models=s.normalize_role_models({})),
                list_agents=lambda *a, **kw: [],
                gateway_status=lambda: {"webapp_ok": False},
            ),
            s.ThreadingHTTPServer(("127.0.0.1", 0), DemoHandler) as http,
        ):
            url = "http://127.0.0.1:" + str(http.server_port)
            print(url, flush=True)
            threading.Thread(target=http.serve_forever, daemon=True).start()
            try:
                if "--serve" in sys.argv:
                    def poll():
                        while not stopped.wait(3):
                            s.portfolio.tick(s)
                            s.flow_tick()
                            s.portfolio.auto_tests(s)
                            s.dag.tick(s)

                    stopped=threading.Event()
                    threading.Thread(target=poll,daemon=True).start()
                    import webbrowser

                    webbrowser.open(url)
                    try:
                        input("按回车关闭临时演示。")
                    finally:
                        stopped.set()
                else:
                    browser_test(url)
            finally:
                http.shutdown()
                if lab.state()[1]:
                    lab.wait()
    finally:
        lab.doCleanups()


def browser_test(url):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        from pathlib import Path
        import os

        local = Path(os.environ.get("LOCALAPPDATA", ".")) / "ms-playwright"
        browser = pw.chromium.launch(
            executable_path=next(local.glob("chromium_headless_shell-*/**/chrome-headless-shell.exe"), None)
        )
        page = browser.new_page(viewport={"width": 1440, "height": 950})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("response", lambda r: print(r.url, r.status, r.text()[:240]) if r.status >= 400 else None)
        page.on("dialog", lambda d: d.accept())
        page.set_default_timeout(9000)
        page.goto(url)
        click = page.click
        try:
            click("#btn-inbox")
            page.fill("#v-batch","offline")
            click("[data-op=vPreview]")
            page.wait_for_selector("#v-preview:has-text('flow')")
            click("[data-op=vBatch]")
            page.wait_for_selector("dialog article:has-text('offline')")
            click("[data-op=close]")
            click("#btn-create")
            page.fill("#f-title","首充领取10金币")
            page.fill("#f-body","AC01 首次领取显示 10 枚金币。AC02 重复领取被拒绝。")
            click("#m-submit")
            click("#btn-studio")

            def op(key):
                click("dialog [data-op='" + key + "']")

            page.locator("#st-nodes [data-field=task]").first.fill("客户端主流程及输入校验")
            page.fill("#st-name", "client-server")
            op("template")
            page.wait_for_selector("#st-template option[value='client-server']", state="attached")
            op("知识")
            page.fill("#mem-title", "protocol")
            page.fill("#mem-source", "unit-test")
            page.fill("#mem-text", "no remote writes")
            op("memory")
            page.wait_for_selector("dialog article:has-text('protocol')")
            op("history")
            page.wait_for_selector("dialog article pre:has-text('unit-test')")
            op("成本与成员")
            page.select_option("#st-quality","fast")
            page.check("#st-writer")
            page.fill("#limit-card", "6")
            budgets = dict(tokens="50000", token_reserve="5000", max_steps="24")
            for key, value in budgets.items():
                page.fill(f"[data-budget=card] [data-key={key}]", value)
            page.fill('[data-budget=card] [data-key=cost]',"1")
            page.fill('[data-budget=card] [data-key=reserve]',"0.1")
            page.fill('[data-role=code] [data-key=skills]',"Lua")
            page.select_option('[data-role=docs] select',"mock")
            for i in range(3):
                page.locator('[data-model=mock] input').nth(i).fill(str(i+1))
            op("policy")
            page.wait_for_selector("dialog .studio-error:has-text('已更新')")
            assert page.locator('[data-role=code] [data-key=skills]').input_value()=="Lua"
            assert page.locator('[data-role=docs] select').input_value()=="mock"
            assert page.locator("#st-quality").input_value()=="fast"
            assert page.locator("#st-writer").is_checked()
            for key, value in budgets.items():
                assert page.locator(f"[data-budget=card] [data-key={key}]").input_value() == value
            op("检查")
            page.fill("[data-rule-key=covers]","AC01；AC02")
            op("rules")
            page.wait_for_selector("dialog .studio-error:has-text('已更新')")
            op("逐项验收")
            page.fill("#v-answer","每账号一次")
            for select in page.locator("[id^=v-map]").all():
                select.select_option("lab/fixed")
            op("vFreeze")
            page.wait_for_selector("dialog h3:has-text('冻结 v1')")
            op("任务")
            op("manager")
            page.wait_for_selector("dialog progress")
            page.wait_for_selector("#st-template",timeout=40000)
            page.select_option("#st-template", "client-server")
            assert "输入校验" in page.locator("#st-nodes [data-field=task]").first.input_value()
            op("launch")
            page.wait_for_selector("dialog progress")
            page.wait_for_selector("dialog h3:has-text('等待人工验收')", timeout=70000)
            audit=page.locator("dialog article").filter(has=page.locator("b",has_text="audit")).first
            audit.locator("input").fill("重新核对重登场景")
            audit.locator("[data-op=retry]").click()
            page.wait_for_selector("dialog article:has-text('第 2 轮')")
            page.wait_for_selector("dialog h3:has-text('等待人工验收')", timeout=70000)
            op("逐项验收")
            click("dialog section > [data-op=vTest]")
            page.wait_for_selector("dialog article b:has-text('通过')",timeout=20000)
            proof=page.locator("dialog a:has-text('server.log')").first
            assert "/claim" in page.request.get(proof.get_attribute("href") if proof.get_attribute("href").startswith("http") else url+proof.get_attribute("href")).text()
            op("vSign")
            page.wait_for_selector("dialog p:has-text('已确认，待人工合入')")
            op("证据")
            page.wait_for_selector("dialog a:has-text('changes.patch')")
            page.wait_for_selector("dialog a:has-text('proof-reward.png')")
            op("close")
            page.wait_for_selector("details:has-text('分环节 Token')")
            page.wait_for_selector("#q-hold")
            click("#q-hold")
            page.wait_for_selector("#q-hold:has-text('恢复自动接管')")
            click("#btn-flow-approve")
            click("#btn-flow-revert")
            page.wait_for_selector("#btn-flow-approve")
            click("#btn-studio")
            op("项目")
            page.wait_for_selector("dialog article:has-text('首验通过 0/1')")
            assert not errors, errors
            print("Browser OK")
        except Exception:
            print(errors, page.locator("body").inner_text()[-1400:])
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    run()
