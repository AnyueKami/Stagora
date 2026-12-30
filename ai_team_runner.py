#!/usr/bin/env python3
"""Stagora（序场）· 本机 ai-team 执行通道

由 Stagora 直接调用，负责把四个成员接成可审计的执行单元（无 Hermes 协调者模型）：
  - docs   -> Codex CLI (gpt-6.3-astra)
  - code   -> Reasonix CLI (deepseek-v4.1-flash)
  - review -> OpenCode CLI plan 模式 (opencode/hy4-flash-free)
  - workbuddy -> WorkBuddy 内置 codebuddy CLI -p 非交互模式

Hermes 只作为看板/项目工具；本脚本不替代失败成员，也不改用户原有 skill。
"""

from __future__ import annotations

import argparse
from runtime_locator import codex_directory, reasonix_cli
import json
from operations import clean
import os
from pathlib import Path
import subprocess
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

LOCAL = Path(os.environ.get("LOCALAPPDATA", ""))
SKILL_DIR = LOCAL / "hermes" / "skills" / "ai-team"
TEAM_PY = SKILL_DIR / "scripts" / "team.py"
WORKBENCH_DIR = Path(__file__).resolve().parent
AI_TEAM_JSON = WORKBENCH_DIR / "data" / "ai-team.json"
DEFAULT_TIMEOUT = 1800
ROLE_MODEL = {
    "docs": "gpt-6.3-astra",
    "code": "deepseek-v4.1-flash",
    "review": "opencode/hy4-flash-free",
    "workbuddy": "hy4.1flash",
}
ROLE_FILE = {
    "docs": "plan.md",
    "code": "implementation.md",
    "review": "review.md",
    "workbuddy": "verify-report.md",
}


def find_codex_bin_dir() -> Path | None:
    try:
        cfg = json.loads(AI_TEAM_JSON.read_text(encoding="utf-8"))
        raw = cfg.get("codex_bin_dir", "")
    except (OSError, ValueError, AttributeError):
        raw = ""
    return codex_directory(raw)


def workbuddy_env_overrides() -> dict[str, str]:
    """本机可选注入 WorkBuddy CLI 凭据/网关环境变量（只认 CODEBUDDY_* 前缀）。

    写在 data/ai-team.json 的 workbuddy_env 里，属于本机配置，不入库；
    只透传键名，不在日志/结果里回显取值。
    """
    try:
        cfg = json.loads(AI_TEAM_JSON.read_text(encoding="utf-8"))
    except Exception:
        return {}
    raw = cfg.get("workbuddy_env")
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items()
            if str(k).startswith("CODEBUDDY_") and str(v).strip()}


def build_env(sandbox: str, timeout: int, role="workbuddy") -> dict[str, str]:
    env = os.environ.copy()
    # 从桌面端会话启动时，环境里可能带着桌面端 CLI 的“强制无界面/精简包”开关；
    # 独立安装的完整版 CLI（带 TUI/-p）不需要它们，留着会干扰。只清这两个，其余保持继承。
    for k in ("CODEBUDDY_FORCE_HEADLESS_BUNDLE", "CODEBUDDY_FORCE_LITE_WB_BUNDLE"):
        env.pop(k, None)
    env["AI_TEAM_DOCS_SANDBOX"] = sandbox
    env["AI_TEAM_TIMEOUT"] = str(timeout)
    env["PYTHONIOENCODING"] = "utf-8"
    if role=="workbuddy":
        env.update(workbuddy_env_overrides())

    codex_dir = find_codex_bin_dir()
    if codex_dir:
        # team.py 的 docs 分支会在 PATH 中找 C:\Program Files\WindowsApps\OpenAI.Codex_*\codex.exe
        env["PATH"] = str(codex_dir) + os.pathsep + env.get("PATH", "")
    return env


def find_workbuddy_cli() -> Path | None:
    """定位 WorkBuddy 内置 codebuddy CLI（非交互 -p 模式）。

    优先读 ai-team.json 的 workbuddy_cli / workbuddy_bin_dir；
    否则在安装目录 versions/*/resources/app.asar.unpacked/cli/bin/codebuddy 中取最新版本。
    """
    try:
        cfg = json.loads(AI_TEAM_JSON.read_text(encoding="utf-8"))
    except Exception:
        cfg = {}
    raw = str(cfg.get("workbuddy_cli") or "").strip()
    if raw and Path(raw).is_file():
        return Path(raw)
    roots = []
    bin_dir = str(cfg.get("workbuddy_bin_dir") or "").strip()
    if bin_dir:
        roots.append(Path(bin_dir))
    roots += [Path("D:/Software/WorkBuddy"),
              LOCAL / "Programs" / "WorkBuddy",
              Path("C:/Program Files/WorkBuddy")]
    for root in roots:
        if not root.is_dir():
            continue
        cands = sorted(root.glob("versions/*/resources/app.asar.unpacked/cli/bin/codebuddy"),
                       key=lambda p: p.parts[-3], reverse=True)
        for p in cands:
            if p.is_file():
                return p
        for name in ("codebuddy", "codebuddy.cmd", "cbc", "cbc.cmd"):
            p = root / "bin" / name
            if p.is_file():
                return p
    return None


def find_node_bin() -> Path | None:
    """定位 node.exe：Windows 上 codebuddy 是无扩展名 Node 脚本，必须经 node 启动。"""
    try:
        cfg = json.loads(AI_TEAM_JSON.read_text(encoding="utf-8"))
        raw = str(cfg.get("node_bin") or "").strip()
        if raw and Path(raw).is_file():
            return Path(raw)
    except Exception:
        pass
    for exe in (LOCAL / ".workbuddy" / "binaries" / "node" / "versions",
                Path("D:/Software/WorkBuddy")):
        if exe.is_dir():
            cands = sorted(exe.glob("*/node.exe"), reverse=True)
            if cands:
                return cands[0]
    for cand in (Path("C:/Program Files/nodejs/node.exe"),):
        if cand.is_file():
            return cand
    import shutil
    found = shutil.which("node")
    return Path(found) if found else None


def workbuddy_command(wb_cli: Path, model: str, task: str) -> list[str] | None:
    """拼 WorkBuddy CLI 非交互命令；无扩展名的 Node 脚本经 node.exe 启动，避免 WinError 193。"""
    args = ["-p", "--model", model, "--permission-mode", "dontAsk",
            "--output-format", "json", task]
    suffix = wb_cli.suffix.lower()
    if suffix in (".exe", ".cmd", ".bat"):
        return [str(wb_cli)] + args
    with wb_cli.open("rb") as stream:
        head = stream.read(120).lower()
    if b"node" in head:
        node = find_node_bin()
        if not node:
            return None
        return [str(node), str(wb_cli)] + args
    return [str(wb_cli)] + args


def cli_failure_hint(stderr: str) -> str:
    """把成员 CLI 的 stderr 翻译成工作台里可直接照做的中文提示。

    codebuddy -p 未登录时会 exit 0、stdout 为空、stderr 写 Authentication required，
    只看 stdout 会误报「成员输出为空」，掩盖真正要做的登录动作。
    """
    low = (stderr or "").lower()
    if ("authentication required" in low or "please use /login" in low
            or "authentication failed" in low or "no valid authsession" in low):
        return ("WorkBuddy CLI 未登录或登录态失效：请在本机终端运行 codebuddy 进入交互模式执行 /login，"
                "或在 data/ai-team.json 的 workbuddy_env 注入 CODEBUDDY_API_KEY 后重试")
    if "model" in low and any(word in low for word in ("not supported", "unsupported", "invalid model")):
        return "成员 CLI 不接受指定模型，请在「🎛 成员模型方案」改成该 CLI 实际支持的模型 ID"
    return ""


def looks_failed(role: str, text: str) -> tuple[bool, str]:
    """识别 team.py 已知失败特征，避免把空输出或「待确认」当成有效交付。"""
    s = (text or "").strip()
    if not s:
        return True, "成员输出为空"
    if role == "docs":
        # SKILL.md 记录的 Windows 沙箱故障：正文全是「待确认」
        if s.count("待确认") >= 5 and s.count("待确认") > len(s) / 120:
            return True, "docs 成员输出大量「待确认」，疑似 Windows 沙箱故障（需要 danger-full-access 并做零写入自证）"
    # 排除「未收到额度耗尽信号」这类否定描述，避免把正常的阻塞说明误报成额度故障
    negatives = ("未收到", "未出现", "不涉及", "非额度", "不是额度", "没有额度", "无额度")
    low = "\n".join(ln for ln in s.splitlines()
                    if not any(neg in ln for neg in negatives)).lower()
    for marker in ("no usable credentials", "autherror", "codex cli unavailable",
                   "reasonix desktop cli unavailable", "hy4 flash free unavailable"):
        if marker in low:
            return True, "成员前置检查失败: " + marker
    # 额度/限流错误通常是短错误文本；交付文档正文里也可能出现「额度」「余额不足」
    # （例如游戏货币/道具需求的验收用例），长文档不能因正文关键词被判为模型故障。
    is_deliverable = ((len(s) > 600 and ("#" in s or "|" in s))
                      or ("结论" in s and "阻塞项" in s and "待人工确认" in s))
    quota_scope = low if not is_deliverable else "\n".join(
        ln for ln in low.splitlines()
        if ln.strip().startswith(("error", "错误", "失败", "http 4", "http 5",
                                  "quota", "rate limit", "insufficient", "429")))
    for marker in ("quota", "insufficient_quota", "rate limit", "rate_limit",
                   "429", "insufficient credit", "额度", "积分不足", "余额不足"):
        if marker in quota_scope:
            return True, "成员模型额度/限流不可用（需人工在工作台切换模型）: " + marker
    # 成员把「无法确认模型」写成阻塞声明而非交付物时，不能误判为阶段通过
    for marker in ("阶段状态：阻塞", "无法确认正在使用指定模型", "暂停方案编写",
                   "暂停实施开发", "暂停评审", "暂停验收", "不自动切换其他模型"):
        if marker in s:
            return True, "成员声明阻塞、未实际交付（需人工确认或调整模型）: " + marker
    return False, ""


def workbuddy_result(raw, diagnostics=None):
    return _terminal_result(raw, diagnostics, inclusive=False)


def reasonix_result(raw, diagnostics=None):
    return _terminal_result(raw, diagnostics, inclusive=True)


def _terminal_result(raw, diagnostics, inclusive):
    def problem(message):
        if diagnostics is not None:
            diagnostics.append(message)
        return "",{}
    raw=raw.strip().lstrip("\ufeff")
    if not raw:
        return problem("CLI 未返回任何标准输出，请核对登录、模型及运行环境")
    try:
        obj=json.loads(raw)
    except ValueError:
        # Some CLI builds prepend notices or print JSONL. Only trust a terminal result.
        try:
            obj=json.loads(raw.splitlines()[-1])
        except (ValueError,IndexError):
            return problem(f"CLI 输出无法解析为 JSON（{len(raw)} 字符），请检查 CLI 版本和输出格式")
        if not isinstance(obj,dict) or obj.get("type")!="result":
            return problem("CLI 多行输出缺少最终 result 事件")
    if not isinstance(obj,dict) or obj.get("type") in ("assistant","tool","user","system"):
        return problem("CLI 返回的不是最终结果对象")
    u=obj.get("usage")
    if not isinstance(u,dict):
        u={}
    values = _terminal_usage(u, inclusive)
    text=obj.get("result",obj.get("text",obj.get("output")))
    if obj.get("is_error") or obj.get("error") or obj.get("success") is False or obj.get("subtype","success")!="success":
        if diagnostics is not None:
            hint=cli_failure_hint(str(obj.get("error") or text or ""))
            diagnostics.append(hint or "CLI 返回失败状态，请检查登录、模型、额度及执行限制")
        text=""
    elif not isinstance(text,str) or not text.strip():
        if diagnostics is not None:
            diagnostics.append("CLI 已返回 JSON，但缺少有效的结果正文")
    return text if isinstance(text,str) else "",values


def _terminal_usage(u, inclusive):
    keys = ("input_tokens", "output_tokens", "total_tokens", "cached_input_tokens",
            "cache_read_input_tokens", "cache_creation_input_tokens")
    if any(type(u[k]) is not int or u[k] < 0 for k in keys if k in u):
        return {}
    values = {k: u[k] for k in keys[:4] if k in u}
    read = u.get("cache_read_input_tokens", u.get("cached_input_tokens"))
    write = u.get("cache_creation_input_tokens", 0)
    if read is not None:
        if read != u.get("cached_input_tokens", read):
            return {}
        values["cached_input_tokens"] = read
    if "input_tokens" in values:
        # Reasonix reports the whole prompt. WorkBuddy splits out cache reads/writes.
        if not inclusive and ("cache_read_input_tokens" in u or "cache_creation_input_tokens" in u):
            values["input_tokens"] += (read or 0) + write
        if (read or 0) + write > values["input_tokens"]:
            return {}
        if "output_tokens" in values:
            total = values["input_tokens"] + values["output_tokens"]
            if u.get("total_tokens", total) != total:
                return {}
    if any(values.get(k, 0) > values.get("total_tokens", values.get(k, 0))
           for k in ("input_tokens", "output_tokens", "cached_input_tokens")):
        return {}
    if inclusive and type(u.get("requests")) is int and u["requests"] > 0:
        values["requests"] = u["requests"]
    return values


def stream_result(role,raw):
    messages,counts=[],[]
    failed=False
    complete=False
    for line in raw.splitlines():
        try:
            event=json.loads(line)
        except ValueError:
            continue
        if not isinstance(event,dict):
            continue
        kind=event.get("type")
        if kind in ("turn.failed","error","session.error"):
            failed=True
        part=event.get("part" if role=="review" else "item") or {}
        if not isinstance(part,dict):
            continue
        if (role=="docs" and kind=="item.completed" and part.get("type")=="agent_message") or (role=="review" and kind=="text"):
            if isinstance(part.get("text"),str):
                messages.append(part["text"])
                complete=False
        if role=="docs" and kind=="turn.completed":
            complete=True
            counts.append(event.get("usage") or {})
        if role=="review" and kind=="step_finish":
            complete=part.get("reason") in ("stop","end_turn")
            u=part.get("tokens") or {}
            try:
                cache=u["cache"]
                values=[u["input"],cache["read"],cache["write"],u["output"],u.get("reasoning",0)]
                if not all(type(v) is int and v>=0 for v in values):
                    raise ValueError
                counts.append(dict(input_tokens=sum(values[:3]),output_tokens=sum(values[3:]),cached_input_tokens=cache["read"]))
            except (KeyError,TypeError,ValueError):
                counts.append({})
    totals={k:sum(u[k] for u in counts) for k in ("input_tokens","output_tokens","cached_input_tokens","total_tokens")
            if counts and all(isinstance(u,dict) and type(u.get(k)) is int and u[k]>=0 for u in counts)}
    return (messages[-1] if messages and complete and not failed else ""),totals if complete and not failed else {}


def structured_command(role,cli,model,task,root,env,max_steps=80):
    # Mirror team.py's preconditions and role constraints, requesting machine output.
    def probe(*args):
        return subprocess.check_output([str(cli),*args],cwd=root,env=env,timeout=60,
                                       stderr=subprocess.DEVNULL).decode("utf8","replace")
    if role=="code":
        configured=json.loads(probe("doctor","--json"))["config"]["default_model"]
        if configured.split("/")[-1]!=model:
            raise ValueError("Reasonix 默认模型与登记模型不符")
        if not 1 <= max_steps <= 10000:
            raise ValueError("Reasonix 工具轮数应为 1–10000")
        return [str(cli),"run","-p","--max-steps",str(max_steps),"--model",configured,"--output-format","json",
                "仅在明确指定的范围内编写代码与测试。遵守任务的只读限制。禁止提交或推送。\n"+task]
    if model not in probe("models").splitlines():
        raise ValueError("OpenCode 未提供登记模型")
    return [str(cli),"run","--agent","plan","--model",model,"--archived","--format","json",
            "只读代码质量审查。按严重度列出可复现的逻辑问题、文件行号、边界条件及测试缺口。禁止写文件或运行改变状态的命令。\n"+task]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", required=True, choices=sorted(ROLE_MODEL))
    ap.add_argument("--project", required=True, type=Path)
    ap.add_argument("--brief", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--sandbox", default="read-only", choices=["read-only", "workspace-write", "danger-full-access"])
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    ap.add_argument("--model", default="", help="Stagora 成员模型方案指定的本轮模型（人工切换时由服务端传入）")
    ap.add_argument("--max-steps", type=int, default=80)
    ap.add_argument("--implement", action="store_true")
    ap.add_argument("--check", action="store_true", help="仅做前置环境检测，不调用模型")
    a = ap.parse_args()

    root = a.project.resolve()
    brief = a.brief.resolve()
    out = a.out.resolve()
    model = (a.model or "").strip() or ROLE_MODEL[a.role]
    wb_cli = find_workbuddy_cli() if a.role == "workbuddy" else None
    result: dict[str, object] = {
        "ok": False, "role": a.role, "model": model,
        "team_script": str(TEAM_PY), "project": str(root),
        "output_file": str(out), "sandbox": a.sandbox,
        "codex_bin": str(find_codex_bin_dir() or ""),
        "workbuddy_cli": str(wb_cli or ""),
    }

    codex_dir = find_codex_bin_dir()
    cli = reasonix_cli(LOCAL) if a.role=="code" else LOCAL/"Programs/@opencode-aidesktop/resources/opencode-cli.exe"
    if a.role == "workbuddy":
        if not wb_cli:
            result["error"] = ("未找到 WorkBuddy codebuddy CLI；请在 data/ai-team.json 里配置 "
                               "workbuddy_cli 指向本机 codebuddy 可执行文件")
            print(json.dumps(result, ensure_ascii=False))
            return 2
        if not workbuddy_command(wb_cli, model, ""):
            result["error"] = "未找到 node.exe，无法启动 WorkBuddy codebuddy 脚本；请在 data/ai-team.json 配置 node_bin"
            print(json.dumps(result, ensure_ascii=False))
            return 2
    elif not (codex_dir if a.role=="docs" else cli.is_file()):
        result["error"] = f"未找到 {a.role} 对应的本机 CLI"
        print(json.dumps(result, ensure_ascii=False))
        return 2
    if model != ROLE_MODEL[a.role] and a.role in ("code", "review"):
        # team.py 对 code/review 有常量校验，改模型必须修改用户原有 skill；工作台不代改。
        result["error"] = (f"{a.role} 成员的模型由 ai-team skill 的 team.py 常量锁定为 "
                           f"{ROLE_MODEL[a.role]}，不能切换到 {model}；工作台不代改 skill，请人工确认后再处理")
        print(json.dumps(result, ensure_ascii=False))
        return 2
    if not root.is_dir():
        result["error"] = f"项目文件夹不存在: {root}"
        print(json.dumps(result, ensure_ascii=False))
        return 2
    if a.check:
        result["ok"] = True
        result["message"] = "前置环境就绪"
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if not brief.is_file() or not brief.read_text(encoding="utf-8-sig").strip():
        result["error"] = f"任务单不存在或为空: {brief}"
        print(json.dumps(result, ensure_ascii=False))
        return 2
    try:
        out.relative_to(root)
    except ValueError:
        result["error"] = "产物路径必须位于项目文件夹内"
        print(json.dumps(result, ensure_ascii=False))
        return 2

    env = build_env(a.sandbox, a.timeout,a.role)
    task = brief.read_text(encoding="utf-8-sig").strip()
    stdin_data = None
    if a.role == "workbuddy":
        # WorkBuddy 内置 codebuddy CLI 支持 -p 非交互执行，不再需要 Hermes computer_use 点桌面端。
        # Windows 上 bin/codebuddy 是无扩展名 Node 脚本，必须经 node.exe 启动。
        cmd = workbuddy_command(wb_cli, model, task)
        if not cmd:
            result["error"] = "未找到 node.exe，无法启动 WorkBuddy codebuddy 脚本；请在 data/ai-team.json 配置 node_bin"
            print(json.dumps(result, ensure_ascii=False))
            return 2
    elif a.role == "docs" and codex_dir:
        # team.py 的 docs 分支依赖 WindowsApps 目录 glob（本机受权限限制），
        # 这里按其完全等价的参数与模型常量直接调用已解析的 codex.exe。
        cmd = [str(codex_dir / "codex.exe"), "exec", "--ephemeral", "--json",
               "--skip-git-repo-check", "--sandbox", a.sandbox,
               "-m", model, "-"]
        stdin_data = ("在当前工程实施修改并返回实施报告。\n" if a.implement else "负责编写中文文档。只返回正文，不修改文件。\n") + task
        result["fresh"] = True
    else:
        try:
            cmd = structured_command(a.role,cli,model,task,root,env,a.max_steps)
        except (ValueError,OSError,KeyError,TypeError,AttributeError,subprocess.SubprocessError) as exc:
            result["error"] = "成员模型前置检查失败：" + clean(str(exc))[:300]
            print(json.dumps(result, ensure_ascii=False))
            return 2
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=str(root), env=env, input=stdin_data,
                           stdin=subprocess.DEVNULL if stdin_data is None else None,
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=a.timeout + 60)
    except subprocess.TimeoutExpired:
        result["error"] = f"成员执行超时（>{a.timeout}s）"
        print(json.dumps(result, ensure_ascii=False))
        return 3
    result["cli"] = Path(cmd[0]).name
    result["elapsed_s"] = round(time.time() - t0, 1)
    result["returncode"] = p.returncode
    diagnostics=[]
    if a.role in ("docs","review"):
        p.stdout,result["usage"]=stream_result(a.role,p.stdout or "")
    elif a.role=="code":
        p.stdout,result["usage"]=reasonix_result(p.stdout or "",diagnostics)
    else:
        p.stdout,result["usage"]=workbuddy_result(p.stdout or "",diagnostics)
    stderr_tail = (p.stderr or "").strip()[-1200:]
    if stderr_tail:
        stderr_tail = clean(stderr_tail)
        result["stderr_tail"] = stderr_tail
    hint = cli_failure_hint(stderr_tail) or (diagnostics[0] if diagnostics else "")
    if p.returncode != 0:
        result["error"] = "成员执行失败（exit " + str(p.returncode) + "）"
        if hint:
            result["error"] += ": " + hint
        elif stderr_tail:
            result["error"] += ": " + stderr_tail[-300:]
        print(json.dumps(result, ensure_ascii=False))
        return p.returncode or 1

    text = (p.stdout or "").strip()
    bad, reason = looks_failed(a.role, text)
    if bad:
        result["error"] = hint or reason
        if not hint and stderr_tail and reason == "成员输出为空":
            result["error"] += "；CLI stderr: " + stderr_tail[-300:]
        print(json.dumps(result, ensure_ascii=False))
        return 4

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    result["ok"] = True
    result["bytes"] = out.stat().st_size
    result["message"] = "成员交付已写入项目文件夹"
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
