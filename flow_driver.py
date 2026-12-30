"""Run local, operator-registered scenarios. Never publish argv or raw stdout."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

if __name__ != "__main__":
    import managed_process as jobs


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def registry(data, slug):
    path = data / "drivers" / (slug + ".json")
    if not path.exists():
        return {}
    configs = json.loads(path.read_text("utf-8-sig"))
    if (
        not isinstance(configs, dict)
        or configs.get("schema") != 1
        or not isinstance(configs.get("drivers"), dict)
    ):
        raise ValueError("需要驱动配置 schema 1")
    for name, cfg in configs["drivers"].items():
        if (
            not name
            or "/" in name
            or not isinstance(cfg, dict)
            or not isinstance(cfg.get("cases"), dict)
        ):
            raise ValueError("驱动名称或场景无效")
        for key, case in cfg["cases"].items():
            if not key or "/" in key or not isinstance(case, dict):
                raise ValueError("驱动场景无效")
            if not isinstance(case.get("expect"), dict):
                raise ValueError("场景缺预期字段")
            if any(
                not isinstance(case.get(k, []), list)
                or not all(isinstance(v, str) for v in case.get(k, []))
                for k in ("start", "ready", "prepare", "argv", "files")
            ):
                raise ValueError("本机驱动命令或证据配置无效")
            if any(
                word in json.dumps(case["expect"]).lower()
                for word in ("password", "token", "secret", "api_key", "bearer ")
            ):
                raise ValueError("不得将凭据作为断言")
    return configs["drivers"]


def argv(args, folder):
    return [
        s.replace("{python}", sys.executable).replace("{run}", str(folder))
        for s in args
    ]


def simulated(cfg):
    return bool(cfg.get("fixture")) or any(
        Path(arg).name in ("reward_game.py", "local_flow.py")
        for case in cfg.get("cases", {}).values()
        for arg in case.get("argv", [])
    )


def inspect(cfg):
    if not cfg:
        return "未登记驱动"
    if not cfg.get("version") or not cfg.get("cases"):
        return "缺版本或场景"
    for case in cfg["cases"].values():
        if case.get("adapter", "cli") not in ("cli", "window", "browser"):
            return "不支持的适配器"
        if not case.get("expect") or not isinstance(case["expect"], dict):
            return "缺结构化断言"
        if any(
            type(v) not in (int, float, str, bool) or v == ""
            for v in case["expect"].values()
        ):
            return "预期只支持非空标量"
        if set(case.get("files", [])) - {"screen.png", "server.log"}:
            return "证据文件名错误"
        for command in [case.get(key) for key in ("start", "prepare", "argv", "ready")]:
            if command and (
                not isinstance(command, list)
                or not all(isinstance(v, str) for v in command)
            ):
                return "命令应为参数数组"
            if command and not Path(argv(command, "")[0]).is_absolute():
                return "请登记绝对路径"
            if command and not shutil.which(argv(command, "")[0]):
                return "命令不可用"
        if not case.get("argv") and case.get("adapter") not in ("browser", "window"):
            return "缺适配器"
        if case.get("adapter") == "window" and os.name != "nt":
            return "需要 Windows"
    return ""


def adapter(case, folder):
    if case["adapter"] == "browser":
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.launch(**case.get("launch", {}))
            page = browser.new_page()
            page.goto(case["url"])
            for action in case["actions"]:
                if "click" in action:
                    page.locator(action["click"]).click()
                elif "fill" in action:
                    page.locator(action["fill"]).fill(os.environ[action["env"]])
                elif "wait" in action:
                    page.locator(action["wait"]).wait_for()
                else:
                    raise ValueError()
            page.screenshot(
                path=folder / "screen.png",
                mask=[page.locator(a["fill"]) for a in case["actions"] if "fill" in a],
            )
            values = {
                key: page.locator(sel).inner_text() for key, sel in case["read"].items()
            }
            browser.close()
            return values
    import ctypes
    from ctypes import wintypes as w
    from PIL import ImageGrab

    u = ctypes.windll.user32
    u.FindWindowW.restype = w.HWND
    hwnd = w.HWND(u.FindWindowW(None, case["title"]))
    rect = w.RECT()
    u.GetForegroundWindow.restype = w.HWND
    if (
        not hwnd
        or u.GetForegroundWindow() != hwnd.value
        or not u.GetWindowRect(hwnd, ctypes.byref(rect))
    ):
        raise ValueError()
    for x, y in case["clicks"]:
        if not (
            0 <= x < min(32768, rect.right - rect.left)
            and 0 <= y < min(32768, rect.bottom - rect.top)
        ):
            raise ValueError()
        for msg, key in ((513, 1), (514, 0)):
            if not u.PostMessageW(hwnd, msg, key, x | (y << 16)):
                raise ValueError()
        time.sleep(0.3)
    if u.GetForegroundWindow() != hwnd.value:
        raise ValueError()
    ImageGrab.grab(
        (rect.left, rect.top, rect.right, rect.bottom), all_screens=True
    ).save(folder / "screen.png")
    return {}


def worker(path, name, key, folder):
    case = json.loads(path.read_text("utf-8-sig"))["drivers"][name]["cases"][key]
    proc = None

    def call(cmd):
        return subprocess.run(argv(cmd, folder), capture_output=True, timeout=15)

    try:
        if case.get("start"):
            proc = subprocess.Popen(
                argv(case["start"], folder),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        if case.get("ready"):
            for i in range(40):
                if call(case["ready"]).returncode == 0:
                    break
                time.sleep(0.25)
            else:
                return 125
        if case.get("prepare") and call(case["prepare"]).returncode:
            return 125
        values = (
            adapter(case, folder)
            if case.get("adapter") in ("browser", "window")
            else {}
        )
        if case.get("argv"):
            p = call(case["argv"])
            if p.returncode:
                return 125 if p.returncode == 125 else 2
            data = json.loads(p.stdout)
            if not isinstance(data, dict) or values.keys() & data.keys():
                return 2
            values.update(data)
        print(json.dumps(values, allow_nan=False))
        return 0
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            proc.wait(4)


def fingerprint(data, slug):
    configs = registry(data, slug)
    files = {}
    for cfg in configs.values():
        for case in cfg["cases"].values():
            for key in ("argv", "start", "ready", "prepare"):
                for arg in case.get(key, []):
                    if (
                        len(arg) < 240
                        and Path(arg).is_absolute()
                        and Path(arg).is_file()
                    ):
                        files[arg] = sha(Path(arg))
    return configs, files


def seal(folder):
    if not folder.is_dir() or folder.is_symlink():
        return {}
    return {
        p.name: sha(p)
        for p in folder.iterdir()
        if p.name in ("result.json", "screen.png", "server.log")
        and p.is_file()
        and not p.is_symlink()
        and p.stat().st_size
    }


def execute(data, slug, root, name, key, version):
    run = uuid.uuid4().hex
    folder = data / "proof" / run
    folder.mkdir(parents=True)
    cfg = registry(data, slug).get(name, {})
    case = cfg.get("cases", {}).get(key, {})
    expected = case.get("expect", {})
    record = dict(
        run=run,
        time=int(time.time()),
        driver=name,
        case=key,
        version=version,
        driverVersion=cfg.get("version"),
        fixture=simulated(cfg),
        maxAge=max(1, int(cfg.get("maxAge", 86400))),
        expected=expected,
        actual={},
        status="无法验证",
        reason=inspect(cfg) or ("未映射场景" if not case else ""),
        path=str(folder),
    )
    if record["reason"]:
        return record
    try:
        p = jobs.run(
            run,
            "流程复测",
            [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).resolve()),
                str(data / "drivers" / (slug + ".json")),
                name,
                key,
                str(folder),
            ],
            min(3600, max(1, int(cfg.get("timeout", 60)))),
            cwd=root,
            capture_output=True,
        )
        if p.returncode:
            record["reason"] = "环境或服务未就绪" if p.returncode == 125 else "驱动错误"
        else:
            result = json.loads(p.stdout)
            for k, v in expected.items():
                actual = result.get(k)
                if type(actual) in (str, int, float, bool) and actual != "":
                    record["actual"][k] = (
                        actual
                        if not isinstance(actual, str)
                        else (actual if actual == v else "文本不匹配")
                    )
            if not record["actual"]:
                record["reason"] = "空报告"
            elif any(
                type(expected[k]) != type(v) or (result[k] != expected[k])
                for k, v in record["actual"].items()
            ):
                record.update(status="失败", reason="断言不符")
            elif record["actual"].keys() != expected.keys():
                record.update(status="部分验证", reason="缺断言")
            else:
                record.update(status="通过")
            for file in case.get("files", []):
                if (
                    file not in seal(folder)
                    or (folder / file).stat().st_mtime < record["time"]
                ):
                    record.update(status="无法验证", reason="缺少本轮取证")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        record.update(status="无法验证", reason="超时或报告无效")
    finally:
        jobs.finish(run)
    (folder / "result.json").write_text(
        json.dumps(record, ensure_ascii=False), encoding="utf8"
    )
    record["seal"] = seal(folder)
    return record


if __name__ == "__main__":
    try:
        code = worker(Path(sys.argv[1]), sys.argv[2], sys.argv[3], Path(sys.argv[4]))
    except (OSError, subprocess.TimeoutExpired, ImportError):
        code = 125
    except Exception:
        code = 2
    sys.exit(code)
