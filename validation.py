"""Local checks and bounded evidence for direct execution. No model calls here."""
from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sys
import time


def catalog(data: Path, slug: str) -> list[dict]:
    """Only local operators can register executables, never the browser or agent output."""
    path = data / "checks" / (slug + ".json")
    if not path.exists():
        return []
    items = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(items, list):
        raise ValueError("验证配置须为数组")
    names = set()
    for row in items:
        if not isinstance(row, dict) or row.get("stage") not in ("review", "verify"):
            raise ValueError("检查阶段须为 review 或 verify")
        name = row.get("name")
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError("检查名称不能为空或重复")
        names.add(name)
        for k in ("argv", "paths"):
            v = row.get(k, [])
            if not isinstance(v, list) or not all(isinstance(s, str) and s for s in v):
                raise ValueError(f"{name} 的 {k} 须为字符串数组")
        if row.get("lua") not in (None, "51", "54"):
            raise ValueError("Lua 解析器须为 51 或 54")
        if not row.get("argv") and not row.get("lua"):
            raise ValueError(f"{name} 缺少执行命令")
    return items


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True,
                          timeout=40, check=True).stdout


def snapshot(root: Path, folder: Path):
    """Record dirty files only. Clean files come from the same HEAD on comparison."""
    root, folder = root.resolve(), folder.resolve()
    head = git(root, "rev-parse", "HEAD").strip().decode()
    changed = git(root, "diff", "--relative", "--name-only", "-z", "HEAD", "--", ".")
    new = git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", ".")
    files = {}
    remaining = 4_000_000
    for raw in sorted(set((changed + new).split(b"\0")) - {b""}):
        name = raw.decode("utf-8")
        path = root / name
        if folder in path.parents or root not in path.resolve().parents or path.is_symlink():
            continue
        if not path.is_file():
            files[name] = [None, ""]
            continue
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        text = None
        if path.stat().st_size <= min(remaining, 200_000):
            data = path.read_bytes()
            remaining -= len(data)
            if b"\0" not in data:
                text = data.decode("utf-8", errors="replace")
        files[name] = [digest, text]
    return head, files


def changes(root: Path, folder: Path, before):
    head, now = snapshot(root, folder)
    if not before or head != before[0]:
        raise ValueError("缺少同一版本的实施前基线")
    prior = before[1]
    names = sorted(n for n in prior.keys() | now.keys()
                   if prior.get(n, [0])[0] != now.get(n, [0])[0])
    parts = []
    for name in names[:40]:
        if sum(map(len, parts)) >= 10000:
            break
        if name not in prior:
            patch = git(root, "diff", "--no-ext-diff", "--no-textconv", "--relative",
                        "-U2", "HEAD", "--", ":(literal)" + name).decode("utf-8", "replace")
            if patch:
                parts.append(patch[:10000])
                continue
        a, b = prior.get(name, [0, ""])[1], now.get(name, [0, ""])[1]
        if a is None or b is None:
            parts.append(name + "（二进制或超出摘录限制）")
        else:
            parts.append("".join(difflib.unified_diff(a.splitlines(True), b.splitlines(True),
                                                     name, name, n=2))[:10000])
    return {"files": names, "diff": "\n".join(parts)[:10000], "head": head,
            "hashes": {n: now.get(n, [0])[0] for n in names}}


def check_version(root, folder, evidence):
    if evidence.get("head"):
        head, files = snapshot(root, folder)
        if head != evidence["head"] or any(files.get(n, [0])[0] != value
                                          for n, value in evidence["hashes"].items()):
            raise ValueError("实施后相关文件或版本已改变，请重新核对代码并退回实施")


def run_one(root, argv, timeout, log):
    start = time.monotonic()
    status, code, tail = "unavailable", None, ""
    with tempfile.TemporaryFile() as f:
        try:
            p = subprocess.Popen(argv, cwd=root, stdin=subprocess.DEVNULL,
                                 stdout=f, stderr=subprocess.STDOUT, shell=False)
            try:
                code = p.wait(timeout=timeout)
                status = "pass" if code == 0 else "fail"
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"],
                                   capture_output=True, timeout=10)
                p.kill()
                p.wait()
                tail = "超时，未完成检查\n"
        except (OSError, subprocess.SubprocessError) as exc:
            tail = str(exc) + "\n"
        f.seek(max(0, f.seek(0, 2) - 64000))
        tail += f.read().decode("utf-8", "replace")
    log.write_text(tail, encoding="utf-8")
    return dict(status=status, code=code, seconds=round(time.monotonic()-start, 2),
                log=log.name, detail=tail[-600:] if status != "pass" else "")


def run_checks(root, stage, config, rules, evidence, dest):
    rows = []
    selected = [r for r in rules if r["stage"] == stage]
    files = evidence.get("files", [])
    if stage == "review" and config["git"]:
        selected.insert(0, dict(name="Git 差异格式", git=True))
    for i, rule in enumerate(selected):
        name = rule["name"]
        patterns = rule.get("paths")
        matched = [n for n in files if not patterns or any(
            fnmatch.fnmatchcase(n.casefold(), pattern.casefold()) for pattern in patterns)]
        if patterns and not matched:
            rows.append(dict(name=name, status="skip" if files else "unknown"))
            continue
        log = dest / f"check-{i+1}.log"
        if rule.get("git"):
            if not files:
                rows.append(dict(name=name, status="unknown"))
                continue
            argv = ["git", "diff", "--check", "HEAD", "--"] + [":(literal)" + f for f in files]
            if len(subprocess.list2cmdline(argv)) > 30000:
                rows.append(dict(name=name, status="unavailable", detail="改动文件过多，请拆分任务"))
                continue
        elif rule.get("lua"):
            paths = [n for n in matched if n.lower().endswith(".lua") and (root / n).is_file()]
            if not paths:
                rows.append(dict(name=name, status="skip"))
                continue
            manifest = dest / f"lua-{i}.json"
            manifest.write_text(json.dumps(paths), encoding="utf8")
            argv = [sys.executable, "-B", str(Path(__file__).resolve()), rule["lua"], str(manifest)]
        else:
            argv = [sys.executable if a == "{python}" else a for a in rule["argv"]]
        result = run_one(root, argv, config["timeout"], log)
        if result["code"] == 125:
            result["status"] = "unavailable"
        if stage == "verify" and result["status"] == "pass":
            result["observed"] = log.read_text(encoding="utf8").strip()[-350:]
        rows.append(dict(name=name, **result))
    return rows


def report(failed):
    details = "\n".join(f"- {r['name']} (exit {r['code']}) {r['detail']}" for r in failed)
    return (f"## 结论：needs_changes\n阻塞项: {len(failed)}\n待人工确认: 0\n建议/范围外: 0\n"
            + details[:2400])


if __name__ == "__main__":
    # Parse changed Lua sources in a separate interpreter, never execute them.
    try:
        if sys.argv[1] == "51":
            from lupa.lua51 import LuaRuntime
        else:
            from lupa.lua54 import LuaRuntime
    except ImportError:
        print("Lua parser unavailable: install lupa")
        sys.exit(125)
    runtime = LuaRuntime(encoding=None)
    paths = json.loads(Path(sys.argv[2]).read_text(encoding="utf8"))
    for name in paths:
        data = Path(name).read_bytes().removeprefix(b"\xef\xbb\xbf")
        runtime.compile(data, name=("@" + name).encode("utf8"))
    print(f"Lua syntax OK: {len(paths)}")
