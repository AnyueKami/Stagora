#!/usr/bin/env python3
"""Stagora（序场）· 本机 ai-team 执行通道

由 Hermes 在阶段任务中调用，负责把 ai-team skill 的四个成员接成可审计的执行单元：
  - docs   -> Codex CLI (gpt-6.3-astra)
  - code   -> Reasonix CLI (deepseek-v4.1-flash)
  - review -> OpenCode CLI plan 模式 (opencode/hy4-flash-free)
  - workbuddy -> 生成带 WB- 编号的任务单，交给 Hermes computer_use 发送

Hermes 仍负责协调、汇总与 kanban 状态流转；本脚本不替代失败成员，也不改用户原有 skill。
"""

from __future__ import annotations

import argparse
import json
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
    """定位 Codex CLI 目录：配置优先，其次解析 WindowsApps 别名，最后尝试 glob。"""
    try:
        cfg = json.loads(AI_TEAM_JSON.read_text(encoding="utf-8"))
        raw = str(cfg.get("codex_bin_dir") or "").strip()
        if raw and (Path(raw) / "codex.exe").is_file():
            return Path(raw)
    except Exception:
        pass
    # Git Bash 的 readlink 能解析 WindowsApps 的 AppExecutionAlias（Python/PowerShell 常读不到 Target）
    readlink = Path("C:/Program Files/Git/usr/bin/readlink.exe")
    alias_root = LOCAL / "Microsoft" / "WindowsApps"
    if readlink.is_file():
        for folder in sorted(alias_root.glob("OpenAI.Codex_*")):
            for link in folder.glob("*.exe"):
                try:
                    p = subprocess.run([str(readlink), str(link)], capture_output=True,
                                       text=True, encoding="utf-8", errors="replace", timeout=10)
                    target = p.stdout.strip()
                    if "OpenAI.Codex_" not in target or "WindowsApps" not in target:
                        continue
                    parts = Path(target).parts
                    for i, part in enumerate(parts):
                        if part.lower().startswith("openai.codex_"):
                            cand = Path(*parts[:i + 1]) / "app" / "resources" / "codex.exe"
                            if cand.is_file():
                                return cand.parent
                except Exception:
                    continue
    try:
        for exe in Path("C:/Program Files/WindowsApps").glob("OpenAI.Codex_*/app/resources/codex.exe"):
            return exe.parent
    except Exception:
        pass
    return None


def build_env(sandbox: str, timeout: int) -> dict[str, str]:
    env = os.environ.copy()
    env["AI_TEAM_DOCS_SANDBOX"] = sandbox
    env["AI_TEAM_TIMEOUT"] = str(timeout)
    env["PYTHONIOENCODING"] = "utf-8"
    codex_dir = find_codex_bin_dir()
    if codex_dir:
        # team.py 的 docs 分支会在 PATH 中找 C:\Program Files\WindowsApps\OpenAI.Codex_*\codex.exe
        env["PATH"] = str(codex_dir) + os.pathsep + env.get("PATH", "")
    return env


def looks_failed(role: str, text: str) -> tuple[bool, str]:
    """识别 team.py 已知失败特征，避免把空输出或「待确认」当成有效交付。"""
    s = (text or "").strip()
    if not s:
        return True, "成员输出为空"
    if role == "docs":
        # SKILL.md 记录的 Windows 沙箱故障：正文全是「待确认」
        if s.count("待确认") >= 5 and s.count("待确认") > len(s) / 120:
            return True, "docs 成员输出大量「待确认」，疑似 Windows 沙箱故障（需要 danger-full-access 并做零写入自证）"
    low = s.lower()
    for marker in ("no usable credentials", "autherror", "codex cli unavailable",
                   "reasonix desktop cli unavailable", "hy4 flash free unavailable"):
        if marker in low:
            return True, "成员前置检查失败: " + marker
    for marker in ("quota", "insufficient_quota", "rate limit", "rate_limit",
                   "429", "insufficient credit", "额度", "积分不足", "余额不足"):
        if marker in low:
            return True, "成员模型额度/限流不可用（需人工在工作台切换模型）: " + marker
    return False, ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", required=True, choices=sorted(ROLE_MODEL))
    ap.add_argument("--project", required=True, type=Path)
    ap.add_argument("--brief", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--sandbox", default="read-only", choices=["read-only", "danger-full-access"])
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    ap.add_argument("--model", default="", help="Stagora 成员模型方案指定的本轮模型（人工切换时由服务端传入）")
    ap.add_argument("--check", action="store_true", help="仅做前置环境检测，不调用模型")
    a = ap.parse_args()

    root = a.project.resolve()
    brief = a.brief.resolve()
    out = a.out.resolve()
    model = (a.model or "").strip() or ROLE_MODEL[a.role]
    result: dict[str, object] = {
        "ok": False, "role": a.role, "model": model,
        "team_script": str(TEAM_PY), "project": str(root),
        "output_file": str(out), "sandbox": a.sandbox,
        "codex_bin": str(find_codex_bin_dir() or ""),
    }

    if not TEAM_PY.is_file():
        result["error"] = f"未找到 ai-team skill: {TEAM_PY}"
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

    env = build_env(a.sandbox, a.timeout)
    task = brief.read_text(encoding="utf-8-sig").strip()
    codex_dir = find_codex_bin_dir()
    stdin_data = None
    if a.role == "docs" and codex_dir:
        # team.py 的 docs 分支依赖 WindowsApps 目录 glob（本机受权限限制），
        # 这里按其完全等价的参数与模型常量直接调用已解析的 codex.exe。
        cmd = [str(codex_dir / "codex.exe"), "exec", "--ephemeral",
               "--skip-git-repo-check", "--sandbox", a.sandbox,
               "-m", model, "-"]
        stdin_data = "负责编写中文文档。只返回正文，不修改文件。\n" + task
    else:
        cmd = [sys.executable, str(TEAM_PY), a.role, str(root), str(brief)]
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
    result["elapsed_s"] = round(time.time() - t0, 1)
    result["returncode"] = p.returncode
    stderr_tail = (p.stderr or "").strip()[-1200:]
    if stderr_tail:
        result["stderr_tail"] = stderr_tail
    if p.returncode != 0:
        result["error"] = "成员执行失败（exit " + str(p.returncode) + "）"
        if stderr_tail:
            result["error"] += ": " + stderr_tail[-300:]
        print(json.dumps(result, ensure_ascii=False))
        return p.returncode or 1

    text = (p.stdout or "").strip()
    if a.role == "workbuddy":
        # team.py 只生成任务单，不执行；Hermes 需通过 computer_use 发送并核实回复
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        result["ok"] = True
        result["brief_only"] = True
        result["bytes"] = out.stat().st_size
        result["message"] = "已生成 WorkBuddy 任务单，请 Hermes 用 computer_use 发送并核实带同编号的最终答复，再把复核报告写入 " + str(out)
        print(json.dumps(result, ensure_ascii=False))
        return 0

    bad, reason = looks_failed(a.role, text)
    if bad:
        result["error"] = reason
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
