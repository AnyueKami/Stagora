"""Local checks and bounded evidence for direct execution. No model calls here."""
from __future__ import annotations

import difflib
import fnmatch
import operations
import re
import managed_process
import hashlib
import json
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
    return validate_rules(items)


def validate_rules(items):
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
        for k in ("argv", "paths", "covers", "evidence"):
            v = row.get(k, [])
            if not isinstance(v, list) or not all(isinstance(s, str) and s for s in v):
                raise ValueError(f"{name} 的 {k} 须为字符串数组")
        if any(not re.fullmatch(r"proof-[a-zA-Z0-9_-]+\.(png|jpg|log)",f) for f in row.get("evidence",[])):
            raise ValueError("证据文件名需为 proof-名称.png/.jpg/.log")
        if row.get("lua") not in (None, "51", "54"):
            raise ValueError("Lua 解析器须为 51 或 54")
        if not row.get("argv") and not row.get("lua"):
            raise ValueError(f"{name} 缺少执行命令")
    return items


def rule_view(items):
    fields=("name","stage","paths","covers","evidence","baseline","lua")
    version=hashlib.sha256(json.dumps(items,sort_keys=True).encode()).hexdigest()
    return dict(version=version,rules=[{"paths":[],**{k:r[k] for k in fields if k in r}} for r in items])


def update_rules(data,slug,version,edits):
    items=catalog(data,slug)
    if (not items or rule_view(items)["version"]!=version or not isinstance(edits,list)
            or len(edits)!=len(items)):
        raise ValueError("检查清单已变化，请刷新后重试")
    for item,edit in zip(items,edits):
        if (not isinstance(edit,dict) or edit.get("name")!=item["name"]
                or set(edit)-{"name","paths","covers","evidence","baseline"}):
            raise ValueError("仅可修改已登记的检查范围、基线和证据")
        if "baseline" in edit and (type(edit["baseline"]) is not bool or not item.get("argv")):
            raise ValueError("基线只适用于已登记的测试命令")
        item.update(edit)
    validate_rules(items)
    evidence=set()
    for item in items:
        for k in item.get("covers",[]):
            if not re.fullmatch(r"AC[-_]?\d+",k,re.I):
                raise ValueError("验收项请使用 AC01 格式")
        for name in item.get("evidence",[]):
            if name.lower() in evidence:
                raise ValueError("证据名重复")
            evidence.add(name.lower())
    operations.atomic(data/"checks"/(slug+".json"),json.dumps(items,ensure_ascii=False,indent=2)+"\n")


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True,
                          timeout=40, check=True).stdout


def snapshot(root: Path, folder: Path):
    """Record dirty files only. Clean files come from the same HEAD on comparison."""
    root, folder = root.resolve(), folder.resolve()
    head = git(root, "rev-parse", "HEAD").strip().decode()
    changed = git(root, "diff", "--no-renames", "--relative", "--name-only", "-z", "HEAD", "--", ".")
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
    # Batch tracked excerpts in a single Git command. Binary assets stay out of the prompt.
    candidates=[n for n in names[:40] if n not in prior]
    tracked=set()
    if candidates and len(subprocess.list2cmdline(candidates))<20000:
        args=[":(literal)"+n for n in candidates]
        tracked={n.decode("utf8") for n in git(root,"diff","--relative","--no-renames","--name-only","-z","HEAD","--",*args).split(b"\0") if n}
        if tracked:
            patch=git(root,"diff","--no-ext-diff","--no-textconv","--no-renames","--relative",
                      "-U2","HEAD","--",*args).decode("utf8","replace")
            parts.append(patch[:10000])
    for name in names[:40]:
        if sum(map(len, parts)) >= 10000:
            break
        if name in tracked:
            continue
        a, b = prior.get(name, [0, ""])[1], now.get(name, [0, ""])[1]
        if a is None or b is None:
            parts.append(name + "（二进制或超出摘录限制）")
        else:
            parts.append("".join(difflib.unified_diff(a.splitlines(True), b.splitlines(True),
                                                     name, name, n=2))[:10000])
    return {"files": names, "diff": "\n".join(parts)[:10000], "head": head,
            "dirty":{n:v[0] for n,v in now.items()}, "hashes": {n: now.get(n, [0])[0] for n in names}}


def check_version(root, folder, evidence):
    if evidence.get("head"):
        head, files = snapshot(root, folder)
        if head != evidence["head"] or ("dirty" in evidence and evidence["dirty"]!={n:v[0] for n,v in files.items()}) or any(files.get(n, [0])[0] != value
                                          for n, value in evidence["hashes"].items()):
            raise ValueError("实施后相关文件或版本已改变，请重新核对代码并退回实施")


def run_one(root, argv, timeout, log, key=None, label="检查"):
    start = time.monotonic()
    status, code, tail = "unavailable", None, ""
    with tempfile.TemporaryFile() as f:
        try:
            p = managed_process.run(key, label, argv, timeout, cwd=root, stdin=subprocess.DEVNULL,
                                    stdout=f, stderr=subprocess.STDOUT, shell=False)
            code = p.returncode
            status = "pass" if code == 0 else "fail"
        except subprocess.TimeoutExpired:
            tail = "超时，未完成检查\n"
        except (OSError, subprocess.SubprocessError) as exc:
            tail = str(exc) + "\n"
        f.seek(max(0, f.seek(0, 2) - 64000))
        tail += f.read().decode("utf-8", "replace")
    tail = operations.clean(tail)
    log.write_text(tail, encoding="utf-8")
    return dict(status=status, code=code, seconds=round(time.monotonic()-start, 2),
                log=log.name, detail=tail[-600:] if status != "pass" else "")


def criteria(text):
    return sorted(set(re.findall(r"(?i)(?<![A-Z0-9])AC[-_]?\d+(?![A-Z0-9])", text.upper())))


NEGATIVE=re.compile(r"(?i)(?<![a-z])(?:skipped|skip|not run|pending|failed|fail|failure|unavailable|not tested|no tests|0 tests|not pass(?:ed)?)(?![a-z])|未执行|未运行|未覆盖|跳过|待人工|不通过|未通过|失败|未测试")


def observed(row):
    text=row.get("observed","").strip()
    return (row["status"]=="pass" and text and not row.get("inconclusive") and not NEGATIVE.search(text)
            and not re.fullmatch(r"(?i)(?:(?:AC[-_]?\d+|[\s,，;；])+|PASS|OK)",text))


def coverage(required, rows):
    passed = [r for r in rows if observed(r)]
    found = {k.upper():r["name"] for r in passed for k in r.get("covers",[])+criteria(r["observed"])}
    return {k.upper():found.get(k.upper(),"待人工") for k in required}


def normalized(detail):
    detail = re.sub(r"(?i)(?:[A-Z]:)?[\\/](?:[^\\/\s]+[\\/])*?(?:temp|tmp)[\\/][^\\/\s]+[\\/]", "<tmp>/", detail)
    detail = re.sub(r"\b(?:\d{4}[-/]\d\d[-/]\d\d[T ])?\d\d:\d\d:\d\d(?:[.,]\d+)?Z?", "<time>", detail)
    return re.sub(r"\s+", " ", re.sub(r"\b\d+(?:\.\d+)?(?:ms|s)\b", "<duration>", detail)).strip()


def before_changes(root,config,rules,dest,key):
    baseline={}
    for i,r in enumerate(rules):
        if r.get("baseline") is not True or not r.get("argv"):
            continue
        folder=dest/"baseline"
        folder.mkdir(exist_ok=True)
        log=dest/f"check-{20000+i}.log"
        argv=[sys.executable if a=="{python}" else a.replace("{evidence}",str(folder)) for a in r["argv"]]
        result=run_one(root,argv,config["timeout"],log,key,r["name"]+" · 基线")
        if result["status"]=="pass":
            baseline[r["name"]]="pass"
        elif result["status"]=="fail" and result["code"]!=125:
            baseline[r["name"]]=hashlib.sha256(json.dumps([r,result["code"],normalized(result["detail"])],sort_keys=True).encode()).hexdigest()
    return baseline


def run_checks(root, stage, config, rules, evidence, dest, key=None):
    rows = []
    selected = [r for r in rules if r["stage"] == stage]
    files = evidence.get("files", [])
    if stage == "review" and config["git"]:
        selected.insert(0, dict(name="Git 差异格式", git=True))
    for i, rule in sorted(enumerate(selected), key=lambda pair: pair[1]["name"] not in evidence.get("replay", [])):
        name = rule["name"]
        patterns = rule.get("paths")
        matched = [n for n in files if not patterns or any(
            fnmatch.fnmatchcase(n.casefold(), pattern.casefold()) for pattern in patterns)]
        if patterns and not matched and name not in evidence.get("replay",[]):
            rows.append(dict(name=name, status="skip" if files else "unknown"))
            continue
        log = dest / f"check-{i+1+(10000 if stage=='verify' else 0)}.log"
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
            argv = [sys.executable if a == "{python}" else a.replace("{evidence}",str(dest)) for a in rule["argv"]]
        if any((dest/name).exists() for name in rule.get("evidence",[])):
            rows.append(dict(name=name,status="unavailable",detail="同轮证据文件名重复，不能复用旧文件"))
            continue
        result = run_one(root, argv, config["timeout"], log, key, name)
        if result["code"] == 125:
            result["status"] = "unavailable"
        if stage == "verify" and result["status"] == "pass":
            output=log.read_text(encoding="utf8").strip()
            result["observed"] = output[-350:]
            result["inconclusive"]=bool(NEGATIVE.search(output))
            if not observed(result):
                result["inconclusive"]=True
                result["detail"]="缺少有效流程输出或包含未通过、跳过的场景"
        result["covers"] = rule.get("covers",[])
        if result["status"]=="fail":
            signature=hashlib.sha256(json.dumps([rule,result["code"],normalized(result["detail"])],sort_keys=True).encode()).hexdigest()
            prior=evidence.get("baseline",{}).get(name)
            result.update(signature=signature,origin="历史失败" if signature==prior else "新增或变化" if prior else "缺少基线")
        for filename in rule.get("evidence",[]):
            file = dest/filename
            if (not re.fullmatch(r"proof-[a-zA-Z0-9_-]+\.(?:png|jpg|log)",filename)
                    or not file.is_file() or file.is_symlink() or file.resolve().parent != dest.resolve()
                    or not 0 < file.stat().st_size <= 16000000):
                result.update(status="unavailable",detail="缺失或无效的运行证据："+filename)
            elif file.suffix.lower()==".png" and not file.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"):
                result.update(status="unavailable",detail="截图格式无效")
            elif file.suffix.lower()==".jpg" and not file.read_bytes().startswith(b"\xff\xd8\xff"):
                result.update(status="unavailable",detail="截图格式无效")
            else:
                if file.suffix.lower()==".log":
                    file.write_text(operations.clean(file.read_text(encoding="utf8",errors="replace")[-64000:]),encoding="utf8")
                result.setdefault("proof",[]).append(filename)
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
