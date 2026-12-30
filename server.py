#!/usr/bin/env python3
"""Stagora（序场）· Hermes 之上的本地 Web 服务（游戏研发四环节流程版）

零外部依赖，仅使用 Python 标准库。
数据源：Hermes 原生 Kanban（HERMES_HOME/kanban/boards/<slug>/kanban.db、board.json、attachments）仅作项目/看板工具与历史兼容。
工作台自有元数据：data/workbench.db（业务卡阶段进度、编号、执行记录、全局阶段分配审计）、data/agents.json（工程级 Agent 注册表）。
执行：ai-team 直连成员 CLI（ai_team_runner.py），Hermes 不跑协调者模型；关闭绑定时才回退到 Hermes Profile 原生任务。
仅监听 127.0.0.1，供本机浏览器操作。
"""

from __future__ import annotations

import json
import validation
import operations as ops
import quality
import portfolio
import assurance
import light_acceptance as acceptance
import contextlib
import native_dispatch
from reports import verdict_from_report, parse_report_summary as parse_report_summary
import collaboration_engine as dag
import managed_process as jobs
import card_workspace as workspace
from runtime_locator import codex_directory, reasonix_cli
from collections import defaultdict
import mimetypes
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web"
DATA_DIR = ROOT / "data"
LOGS_DIR = ROOT / "logs"
TMP_DIR = DATA_DIR / "tmp"
DATA_DIR.mkdir(exist_ok=True)
LOGS_DIR.mkdir(exist_ok=True)
TMP_DIR.mkdir(exist_ok=True)
WB_DB = DATA_DIR / "workbench.db"
AGENTS_JSON = DATA_DIR / "agents.json"
AI_TEAM_JSON = DATA_DIR / "ai-team.json"
MODULES_JSON = DATA_DIR / "modules.json"
AI_TEAM_RUNNER = ROOT / "ai_team_runner.py"
DEFAULT_MODULES = ["未分类", "策划", "客户端", "服务端", "测试", "集成验证"]

HERMES_HOME = Path(
    os.environ.get("HERMES_HOME")
    or (Path(os.environ["LOCALAPPDATA"]) / "hermes" if os.getenv("LOCALAPPDATA") else Path.home() / ".hermes")
)
BOARDS_DIR = HERMES_HOME / "kanban" / "boards"
HERMES_EXE = shutil.which("hermes")
if not HERMES_EXE:
    candidate = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "hermes.EXE"
    if candidate.exists():
        HERMES_EXE = str(candidate)

PORT = int(os.environ.get("WB_PORT", "8765"))
HOST = "127.0.0.1"
APP_NAME = "Stagora"

SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
TASK_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")
FILENAME_RE = re.compile(r"^[^\x00/\\]{1,200}$")
AGENT_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")

# ---------------------------------------------------------------------------
# 游戏研发四环节流程定义（工程级，所有 Hermes 项目共用）
# ---------------------------------------------------------------------------
STAGE_DEFS: list[dict[str, str]] = [
    {
        "id": "plan", "name": "① 策划方案", "short": "策划",
        "hint": "输出方案/策划文档 + 验收标准 + 测试用例",
        "role": "负责需求拆解与方案编写。输出一份 Markdown 方案文档，必须包含：目标与范围、规则/技术实现方案、可逐条判定的验收标准清单、测试用例表（编号/前置条件/步骤/预期结果）、异常与边界情况。只出文档，不开始实施。",
        "deliverable": "一份 Markdown 方案文档（含验收标准与测试用例），写入本会话归档目录。",
        "filename": "plan.md",
    },
    {
        "id": "impl", "name": "② 实施开发", "short": "实施",
        "hint": "按已通过的方案实现并交付产物",
        "role": "负责按策划方案实施。严格依据上游方案与验收标准完成实现，把代码/资源写入项目文件夹，并输出实现说明（含变更清单与自测结果）。",
        "deliverable": "实现产物 + 实现说明文档，写入本会话归档目录。",
        "filename": "implementation.md",
    },
    {
        "id": "review", "name": "③ 代码评审", "short": "评审",
        "hint": "评审实现与方案一致性，输出评审结论",
        "role": "负责独立评审。对照上游方案、验收标准与实施产物，检查功能一致性、边界条件、缺陷与可维护性问题，输出评审报告（含问题清单与 pass / needs_changes 结论）。不直接修改实现代码。",
        "deliverable": "评审报告 Markdown（含问题清单与明确结论），写入本会话归档目录。",
        "filename": "review.md",
    },
    {
        "id": "verify", "name": "④ 功能验收", "short": "验收",
        "hint": "独立核对需求、玩家场景与证据，列出人工实测重点",
        "role": "负责最终验收测试。按方案中的验收标准与测试用例逐条验证实施产物，记录每条结果和证据，输出验收测试报告（含通过/不通过结论、未通过项与复现步骤）。",
        "deliverable": "验收测试报告 Markdown（逐条覆盖验收标准与测试用例，给出明确结论），写入本会话归档目录。",
        "filename": "verify-report.md",
    },
]
LEGACY_TEMPLATES = {s["id"]: s.copy() for s in STAGE_DEFS}
STAGE_DEFS[2].update(name="③ 工程验证", hint="本地检查、关联回归与增量代码评审",
    role="只评审本卡代码差异的正确性、边界和旧功能回归风险。检查结果由平台提供，不重复执行测试，不改代码。",
    deliverable="列出可复现的缺陷、文件位置及未覆盖风险。")
STAGE_DEFS[3].update(name="④ 功能验收", hint="按原始需求核对正常流程与用户可见结果",
    role="从用户视角检查入口、主流程、最终状态和关键异常是否满足原始需求。只使用提供的行为证据，不重审代码。",
    deliverable="每项简述预期、实测证据或待人工步骤。静态分析、自测描述不能代替实际运行。")
STAGE_IDS = [s["id"] for s in STAGE_DEFS]
STAGE_BY_ID = {s["id"]: s for s in STAGE_DEFS}

# 项目级修改范围约束（工程内每个项目独立配置，贯穿四环节任务单与协调提示词）
SCOPE_OPTIONS: dict[str, dict[str, str]] = {
    "both": {
        "label": "客户端 + 服务端",
        "rule": "本项目允许同时修改客户端与服务端逻辑，按需求自主拆分交接。",
    },
    "client": {
        "label": "仅客户端",
        "rule": "本项目只允许修改客户端逻辑与资源；禁止修改、新增或删除服务端逻辑、配置与服务端协议实现。涉及服务端的需求，只在方案与评审中列出「需服务端同事处理」的接口约定与交接清单，不得代写服务端代码。",
    },
    "server": {
        "label": "仅服务端",
        "rule": "本项目只允许修改服务端逻辑与配置；禁止修改、新增或删除客户端逻辑、界面与客户端资源。涉及客户端的需求，只列出「需客户端同事处理」的接口约定与交接清单，不得代写客户端代码。",
    },
    "custom": {
        "label": "自定义约束",
        "rule": "严格按照「补充说明」中列出的修改范围与禁止项执行；超出范围的内容只给出交接清单，不得直接改动。",
    },
}

COLUMNS: list[dict[str, Any]] = [
    {"id": "triage", "name": "待定", "hint": "一句话建卡，仅保存", "kind": "draft"},
    *[{"id": s["id"], "name": s["name"], "hint": s["hint"], "kind": "stage"} for s in STAGE_DEFS],
    {"id": "human", "name": "人工验收", "hint": "四环节完成后，由人工最终确认", "kind": "human"},
    {"id": "done", "name": "完成", "hint": "人工通过后归档交付", "kind": "done"},
    {"id": "parked", "name": "暂不处理", "hint": "阻塞 / 归档", "kind": "parked"},
]
STATUS_LABEL = {
    "triage": "待定", "todo": "待办", "ready": "就绪", "running": "执行中",
    "review": "验收中", "blocked": "阻塞", "archived": "已归档", "done": "完成",
}
LEGACY_COLUMN = {
    "triage": "triage", "todo": "plan", "ready": "plan", "running": "impl",
    "review": "human", "blocked": "parked", "archived": "parked", "done": "done",
}

KNOWN_PROVIDERS = {
    "anthropic", "openai", "deepseek", "google", "openrouter", "nous",
    "bedrock", "ollama", "lmstudio", "xai", "groq", "mistral", "moonshot",
    "zhipu", "qwen", "dashscope", "custom",
}

DISPATCH_LOCK = threading.Lock()
DISPATCH_HISTORY: list[dict[str, Any]] = []
OFFLINE_LAB = False
FLOW_LOCK = threading.RLock()
PROJECT_LOCKS = defaultdict(threading.Lock)
LAST_DISPATCH: dict[str, float] = {}
# ai-team 直连执行器：Hermes 不再跑协调者模型，阶段任务由 Stagora 直接调度成员 CLI
# 并发策略：只有「② 实施开发」限制并发（默认 2，避免同一项目多个实施 Agent 同时改代码冲突）；
# ①策划 / ③评审 / ④验收 不设低上限，避免被排队拖住。
IMPL_CONCURRENCY = max(1, int(os.environ.get("STAGORA_IMPL_PARALLEL", "2") or 2))
STAGE_CONCURRENCY = max(1, int(os.environ.get("STAGORA_STAGE_PARALLEL", "8") or 8))
EXEC_POOL = ThreadPoolExecutor(max_workers=STAGE_CONCURRENCY, thread_name_prefix="stagora-stage")
IMPL_POOL = ThreadPoolExecutor(max_workers=IMPL_CONCURRENCY, thread_name_prefix="stagora-impl")


def stage_executor(stage_id: str) -> ThreadPoolExecutor:
    return IMPL_POOL if stage_id == "impl" else EXEC_POOL
DIRECT_EXEC_PREFIX = "local:"
AGENTS_LOCK = threading.Lock()
_AGENT_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}

# 本机 Hermes CLI 扫描（profile list/describe、skills list、mcp list）单次可达 30~50s，
# 绝不能放在 HTTP 请求路径上。结果持久化到 data/agent-scan.json，只在后台线程刷新。
SCAN_CACHE_FILE = DATA_DIR / "agent-scan.json"
SCAN_TTL = 900.0
_SCAN_LOCK = threading.Lock()
_SCAN_STATE: dict[str, Any] = {"running": False, "ts": 0.0, "data": None, "error": ""}


# ---------------------------------------------------------------------------
# 工作台自有数据库
# ---------------------------------------------------------------------------
def wb_connect():
    return ops.connect(WB_DB)


def init_wb_db() -> None:
    with wb_connect() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS issue_meta (
                board_slug TEXT NOT NULL,
                task_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                issue_key TEXT NOT NULL,
                module TEXT NOT NULL DEFAULT '未分类',
                priority_label TEXT NOT NULL DEFAULT '中',
                created_at INTEGER NOT NULL,
                PRIMARY KEY (board_slug, task_id)
            );
            CREATE TABLE IF NOT EXISTS project_meta (
                board_slug TEXT PRIMARY KEY,
                prefix TEXT NOT NULL DEFAULT 'WB',
                description TEXT,
                workdir TEXT,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS dispatch_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                board_slug TEXT NOT NULL,
                kind TEXT NOT NULL,
                output TEXT NOT NULL,
                exit_code INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS agent_meta (
                profile_name TEXT PRIMARY KEY,
                display_name TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT '',
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS project_agents (
                board_slug TEXT PRIMARY KEY,
                default_agent TEXT NOT NULL DEFAULT '',
                stage_agents TEXT NOT NULL DEFAULT '{}',
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS flow_cards (
                board_slug TEXT NOT NULL,
                root_task_id TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                body TEXT NOT NULL DEFAULT '',
                module TEXT NOT NULL DEFAULT '未分类',
                priority_label TEXT NOT NULL DEFAULT '中',
                created_at INTEGER NOT NULL DEFAULT 0,
                stage TEXT NOT NULL DEFAULT 'draft',
                stage_status TEXT NOT NULL DEFAULT 'draft',
                round INTEGER NOT NULL DEFAULT 1,
                current_task_id TEXT,
                current_agent TEXT,
                native_root_id TEXT,
                blocked_reason TEXT,
                flow_version INTEGER NOT NULL DEFAULT 1,
                started_at INTEGER,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (board_slug, root_task_id)
            );
            CREATE TABLE IF NOT EXISTS flow_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                board_slug TEXT NOT NULL,
                root_task_id TEXT NOT NULL,
                stage TEXT NOT NULL,
                round INTEGER NOT NULL,
                native_task_id TEXT NOT NULL,
                agent TEXT NOT NULL,
                model TEXT NOT NULL DEFAULT '',
                provider TEXT NOT NULL DEFAULT '',
                decision TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                ended_at INTEGER,
                UNIQUE (board_slug, native_task_id)
            );
            CREATE TABLE IF NOT EXISTS flow_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                board_slug TEXT NOT NULL,
                root_task_id TEXT NOT NULL,
                stage TEXT NOT NULL,
                kind TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS local_comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                board_slug TEXT NOT NULL,
                task_id TEXT NOT NULL,
                author TEXT NOT NULL DEFAULT 'user',
                body TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            """
        )
        cols = {r["name"] for r in c.execute("PRAGMA table_info(project_meta)")}
        for col, decl in (("workdir", "TEXT"), ("scope", "TEXT NOT NULL DEFAULT 'both'"),
                          ("scope_note", "TEXT NOT NULL DEFAULT ''")):
            if col not in cols:
                c.execute("ALTER TABLE project_meta ADD COLUMN " + col + " " + decl)
        fcols = {r["name"] for r in c.execute("PRAGMA table_info(flow_cards)")}
        for col, decl in (("title", "TEXT NOT NULL DEFAULT ''"), ("body", "TEXT NOT NULL DEFAULT ''"),
                          ("module", "TEXT NOT NULL DEFAULT '未分类'"),
                          ("priority_label", "TEXT NOT NULL DEFAULT '中'"),
                          ("created_at", "INTEGER NOT NULL DEFAULT 0"),
                          ("native_root_id", "TEXT"),
                          ("paused", "INTEGER NOT NULL DEFAULT 0"),
                          ("checkout", "TEXT NOT NULL DEFAULT ''"),
                          ("source_dir", "TEXT NOT NULL DEFAULT ''"),
                          ("publication", "TEXT NOT NULL DEFAULT ''"),
                          ("pause_reason", "TEXT NOT NULL DEFAULT ''"),
                          ("waiting_question", "TEXT NOT NULL DEFAULT ''")):
            if col not in fcols:
                c.execute("ALTER TABLE flow_cards ADD COLUMN " + col + " " + decl)
        c.execute("CREATE TABLE IF NOT EXISTS project_checks (slug TEXT PRIMARY KEY, settings TEXT NOT NULL)")
        acols = {r["name"] for r in c.execute("PRAGMA table_info(flow_attempts)")}
        c.execute("CREATE INDEX IF NOT EXISTS attempts_card ON flow_attempts(board_slug,root_task_id,id)")
        c.execute("CREATE INDEX IF NOT EXISTS events_card ON flow_events(board_slug,root_task_id,id)")
        for key in ("archive", "checks", "dispatch"):
            if key not in acols:
                c.execute(f"ALTER TABLE flow_attempts ADD COLUMN {key} TEXT NOT NULL DEFAULT ''")
        if "module" not in acols:
            c.execute("ALTER TABLE flow_attempts ADD COLUMN module TEXT NOT NULL DEFAULT '未分类'")
        if "error" not in acols:
            c.execute("ALTER TABLE flow_attempts ADD COLUMN error TEXT NOT NULL DEFAULT ''")
        pacols = {r["name"] for r in c.execute("PRAGMA table_info(project_agents)")}
        if "team_stage_agents" not in pacols:
            c.execute("ALTER TABLE project_agents ADD COLUMN team_stage_agents TEXT NOT NULL DEFAULT '{}'")

        ops.migrate(c)
        c.execute("CREATE TABLE IF NOT EXISTS frozen_templates(slug TEXT,rid TEXT,body TEXT,PRIMARY KEY(slug,rid))")


def frozen(slug,rid):
    with wb_connect() as c:
        row=c.execute("SELECT body FROM frozen_templates WHERE slug=? AND rid=?",(slug,rid)).fetchone()
    return json.loads(row[0]) if row else STAGE_BY_ID


def flow_event(slug: str, root_id: str, stage: str, kind: str, detail: str = "") -> None:
    with wb_connect() as c:
        c.execute(
            "INSERT INTO flow_events(board_slug,root_task_id,stage,kind,detail,created_at) VALUES(?,?,?,?,?,?)",
            (slug, root_id, stage, kind, ops.clean(detail)[:1000], int(time.time())),
        )


def normalize_workdir(raw: str, create: bool = False) -> str:
    """校验并规范化用户指定的本地项目文件夹。"""
    text = os.path.expanduser((raw or "").strip().strip('"').strip("'"))
    if not text:
        return ""
    p = Path(os.path.normpath(text))
    if not p.is_absolute():
        raise ValueError("本地项目文件夹需要完整绝对路径（如 E:\\GL）；也可点「📁 选择」直接浏览本机目录")
    if len(p.parts) <= 1:
        raise ValueError("请指定具体项目子目录，不要选盘符根目录")
    if create and not p.exists():
        p.mkdir(parents=True, exist_ok=True)
    if not p.is_dir():
        raise ValueError("路径不是有效文件夹: " + str(p))
    return str(p)


def project_workdir(slug: str) -> str:
    with wb_connect() as c:
        r = c.execute("SELECT workdir FROM project_meta WHERE board_slug=?", (slug,)).fetchone()
    if r and r["workdir"]:
        return r["workdir"]
    meta_file = board_dir(slug) / "board.json"
    if meta_file.is_file():
        try:
            return (json.loads(meta_file.read_text(encoding="utf-8")).get("default_workdir") or "").strip()
        except Exception:
            pass
    return ""


def project_scope(slug: str) -> dict[str, str]:
    """读取项目级修改范围约束。"""
    with wb_connect() as c:
        r = c.execute("SELECT scope,scope_note FROM project_meta WHERE board_slug=?", (slug,)).fetchone()
    scope = (r["scope"] if r and r["scope"] in SCOPE_OPTIONS else "both")
    note = (r["scope_note"] if r and r["scope_note"] else "").strip()
    return {
        "scope": scope,
        "label": SCOPE_OPTIONS[scope]["label"],
        "rule": SCOPE_OPTIONS[scope]["rule"],
        "note": note,
    }


def scope_block(slug: str) -> str:
    """注入四环节任务单与协调提示词的项目级硬约束。"""
    s = project_scope(slug)
    lines = [
        "## 项目修改范围约束（项目级，强制）",
        f"- 本项目范围：**{s['label']}**",
        f"- 规则：{s['rule']}",
    ]
    if s["note"]:
        lines.append(f"- 补充说明：{s['note']}")
    lines += [
        "- 所有环节（策划、实施、评审、验收）必须遵守上述边界；评审与验收需把「是否越界」列为必查项。",
        "- 若需求包含范围外内容，只输出交接清单与接口约定，不得修改范围外文件；否则本阶段视为不通过。",
    ]
    return "\n".join(lines)




def scope_violation(slug: str, files: list[str]) -> list[str]:
    scope = project_scope(slug)["scope"]
    if scope == "both":
        return []
    blocked = "server" if scope == "client" else "client"
    words = ("server","backend","daemon","hall","gateway","deploy","config/server","serverconfig","internal/service","cmd/server",".go") if blocked=="server" else ("client","frontend","ui","assets","unity","csharp")
    bad=[]
    for name in files:
        low=name.replace("\\","/").lower()
        if any(part in low for part in words):
            bad.append(name)
    return bad


def scope_report_note(slug: str, files: list[str]) -> str:
    bad=scope_violation(slug,files)
    if not bad:
        return ""
    side="服务端" if project_scope(slug)["scope"]=="client" else "客户端"
    return f"检测到范围外{side}文件，未允许继续修改：{'; '.join(bad[:20])}"



def board_display_name(slug: str) -> str:
    """读项目显示名（Hermes board.json 的 name），用于所有 Agent 的归属上下文。"""
    meta_file = board_dir(slug) / "board.json"
    if meta_file.is_file():
        try:
            return str(json.loads(meta_file.read_text(encoding="utf-8")).get("name") or "").strip() or slug
        except Exception:
            pass
    return slug


def safe_dirname(raw: str) -> str:
    """把项目分组名/编号规范成可安全用作目录名的片段。"""
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(raw or "").strip())
    s = s.strip(" .")
    if s in ("", ".", ".."):
        return "未分类"
    return s[:60]


def stage_project_dir(slug: str, module: str, issue_key: str) -> Path:
    """所有 Agent 共用的归档目录：<项目文件夹>/<分组>/<业务卡编号>/。

    各 CLI 的执行 cwd 与产物都落在这里，会话与文件自然按「项目 → 分组」归类；
    仍位于 project_workdir 之下，兼容 declared_artifacts 的目录越界校验。
    """
    wd = project_workdir(slug)
    base = Path(wd) if wd else (TMP_DIR / f"aiteam-{slug}")
    return base / safe_dirname(module) / safe_dirname(issue_key)


def module_context_summary(slug: str, module: str, exclude_root_id: str = "") -> str:
    """只汇总同分组内的既有业务卡与交付物，避免每个独立会话全量检索项目。"""
    with wb_connect() as c:
        rows = c.execute(
            "SELECT root_task_id,title,stage,current_task_id FROM flow_cards "
            "WHERE board_slug=? AND module=? AND root_task_id!=? ORDER BY updated_at DESC LIMIT 6",
            (slug, module, exclude_root_id)).fetchall()
    if not rows:
        return "（本分组暂无其他业务卡记录，本会话为该分组新增内容）"
    lines = []
    for r in rows:
        arts = stage_artifacts(slug, r["current_task_id"] or "") if r["current_task_id"] else []
        paths = "；".join(a["path"] for a in arts[:2])
        lines.append(f"- {r['root_task_id']}｜{r['title']}（当前环节：{r['stage']}）"
                     + (f"｜交付物：{paths}" if paths else ""))
    return "\n".join(lines)


def project_context_block(slug: str, module: str, root_id: str = "", issue_key: str = "") -> str:
    """所有已配置 Agent 共用的「项目 / 分组」身份块，注入每个独立会话的开头。

    无论由哪个 Agent 执行，任务单都自带项目名、分组名、归档目录、修改范围与
    同分组既有记录，使会话从第一句话起就知道自己属于哪里，不必每次重新解释。
    """
    name = board_display_name(slug)
    mod = safe_dirname(module)
    wd = project_workdir(slug) or "（未绑定项目文件夹，使用临时目录）"
    out_dir = stage_project_dir(slug, mod, issue_key or root_id)
    key = issue_key or root_id
    lines = [
        "## 会话归属（项目 / 分组，所有 Agent 通用）",
        f"- 项目：**{name}**（{slug}）",
        f"- 分组（模块）：**{mod}**",
        f"- 项目文件夹：{wd}",
        f"- 本会话归档目录：{out_dir}",
        f"- 本会话编号：{key}",
        "- 本会话为独立会话，但只处理上述项目与分组；所有回答、文件与交付物默认归属此处，不要写到项目外，也不要处理其他项目或分组的需求。",
        "",
        scope_block(slug),
        "",
    ]
    with wb_connect() as c:
        row = c.execute("SELECT title,body FROM flow_cards WHERE board_slug=? AND root_task_id=?",(slug,root_id)).fetchone()
        lines.append("## 有效决策与来源（作为参考）")
        lines.append(ops.memory(c,slug,mod,root_id," ".join(row) if row else ""))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 工程级 Agent 注册表（data/agents.json，可由外部 AI 直接编辑或导入）
# ---------------------------------------------------------------------------
def split_model(model: str, provider: str = "") -> tuple[str, str]:
    model = (model or "").strip()
    provider = (provider or "").strip().lower()
    if not provider and "/" in model:
        head, tail = model.split("/", 1)
        if head.lower() in KNOWN_PROVIDERS and tail:
            provider, model = head.lower(), tail
    return provider, model


def _parse_profile_list(out: str) -> list[dict[str, Any]]:
    rows = []
    for line in out.splitlines():
        s = line.strip()
        if not s or s.startswith("Profile") or set(s) <= set("─━ "):
            continue
        s = s.lstrip("◆◇ ").strip()
        cols = re.split(r"\s{2,}", s)
        if not cols or not re.fullmatch(r"[a-z0-9_-]+", cols[0]):
            continue
        rows.append({
            "name": cols[0],
            "model": cols[1].strip() if len(cols) > 1 else "",
            "gateway": cols[2].strip() if len(cols) > 2 else "",
            "alias": cols[3].strip() if len(cols) > 3 else "",
        })
    return rows


def _parse_skills_list(out: str) -> list[dict[str, str]]:
    skills = []
    for line in out.splitlines():
        s = line.strip()
        if not s.startswith("│"):
            continue
        cells = [x.strip() for x in s.strip("│").split("│")]
        if len(cells) < 5 or cells[0] in ("Name", "─") or cells[0].startswith("─"):
            continue
        skills.append({
            "name": cells[0], "category": cells[1], "source": cells[2],
            "trust": cells[3], "status": cells[4],
        })
    return skills


def scan_cache_read() -> dict[str, Any] | None:
    """读本机扫描缓存：内存优先，其次磁盘（磁盘数据即使过期也先返回，避免首屏等待）。"""
    if _SCAN_STATE["data"] is not None:
        return _SCAN_STATE["data"]
    try:
        if SCAN_CACHE_FILE.is_file():
            d = json.loads(SCAN_CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("agents"), list):
                _SCAN_STATE["data"] = d
                _SCAN_STATE["ts"] = float(d.get("ts") or 0)
                return d
    except Exception:
        pass
    return None


def scan_cache_write(d: dict[str, Any]) -> None:
    _SCAN_STATE["data"] = d
    _SCAN_STATE["ts"] = float(d.get("ts") or time.time())
    try:
        ops.atomic(SCAN_CACHE_FILE, json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _scan_agents() -> list[dict[str, Any]]:
    _, out = run_hermes(["profile", "list"], timeout=120)
    profiles = _parse_profile_list(out)
    with wb_connect() as c:
        metas = {r["profile_name"]: dict(r) for r in c.execute("SELECT * FROM agent_meta")}
    agents = []
    for p in profiles:
        name = p["name"]
        _, dout = run_hermes(["profile", "describe", name], timeout=60)
        desc = "" if dout.startswith("(no description") else dout.strip()
        meta = metas.get(name, {})
        agents.append({
            "name": name,
            "display_name": meta.get("display_name") or name,
            "role": desc or meta.get("role") or "",
            "model": p["model"], "gateway": p["gateway"], "alias": p.get("alias", ""),
        })
    return agents


def _scan_skills() -> list[dict[str, str]]:
    _, out = run_hermes(["skills", "list"], timeout=180)
    return _parse_skills_list(out)


def _scan_mcp() -> list[dict[str, str]]:
    _, out = run_hermes(["mcp", "list"], timeout=90)
    mcp = []
    for line in out.splitlines():
        s = line.strip()
        if not s or "No MCP servers configured" in s or s.startswith("Add one with") or s.startswith("hermes mcp "):
            continue
        mcp.append({"raw": s})
    return mcp


def scan_all_sync() -> dict[str, Any]:
    """全量扫描本机 Hermes 配置（慢，只允许后台线程调用）。"""
    with _SCAN_LOCK:
        old = scan_cache_read() or {}
        agents = _scan_agents()
        skills = _scan_skills()
        mcp = _scan_mcp()
        # 单次 CLI 抖动不应把已有缓存清空（否则界面会误报 Profile 不存在、技能 0 个）
        d = {
            "ts": time.time(),
            "agents": agents or old.get("agents") or [],
            "skills": skills or old.get("skills") or [],
            "mcp": mcp or old.get("mcp") or [],
        }
        scan_cache_write(d)
        return d


def refresh_scan_async(force: bool = False) -> bool:
    """触发一次后台刷新，立即返回；返回当前是否正在刷新。"""
    d = scan_cache_read()
    if not force and d and time.time() - float(d.get("ts") or 0) < SCAN_TTL:
        return False
    if _SCAN_STATE["running"]:
        return True

    def worker():
        try:
            scan_all_sync()
            _SCAN_STATE["error"] = ""
        except Exception as e:
            _SCAN_STATE["error"] = str(e)
        finally:
            _SCAN_STATE["running"] = False

    _SCAN_STATE["running"] = True
    threading.Thread(target=worker, daemon=True, name="agent-scan").start()
    return True


def list_agents(force: bool = False) -> list[dict[str, Any]]:
    """默认只读缓存，永不阻塞请求；force 用于显式导入/校验场景，才同步扫一次。"""
    if force:
        agents = _scan_agents()
        d = dict(scan_cache_read() or {})
        d.update({"agents": agents, "ts": time.time()})
        scan_cache_write(d)
        return agents
    d = scan_cache_read() or {}
    if refresh_scan_async():
        _AGENT_CACHE["ts"] = 0.0
    return d.get("agents") or []


def clear_agent_cache() -> None:
    _AGENT_CACHE["ts"] = 0.0
    _AGENT_CACHE["data"] = None
    refresh_scan_async(force=True)


def empty_registry() -> dict[str, Any]:
    return {"version": 1, "updated_at": int(time.time()),
            "stage_agents": {k: "" for k in STAGE_IDS}, "agents": []}


def load_registry(refresh_profiles: bool = False) -> dict[str, Any]:
    """加载工程级 Agent 配置。

    只有一套体系：ai-team 绑定时工程级 Agent 池就是四个本机成员，四环节分配从成员里选；
    解绑时收敛为 Hermes Profile 池，两种模式切换不丢原有条目（存 hidden_agents）。
    """
    with AGENTS_LOCK:
        data = None
        if AGENTS_JSON.is_file():
            try:
                data = json.loads(AGENTS_JSON.read_text(encoding="utf-8"))
            except Exception:
                data = None
        profiles = list_agents(force=refresh_profiles)
        pnames = {p["name"] for p in profiles}
        if not isinstance(data, dict) or not isinstance(data.get("agents"), list):
            if AGENTS_JSON.is_file():
                raise ValueError("Agent 配置损坏，请从备份恢复，原文件已保留")
            data = empty_registry()
            for p in profiles:
                prov, model = split_model(p["model"])
                data["agents"].append({
                    "id": p["name"], "display_name": p["display_name"] or p["name"],
                    "hermes_profile": p["name"], "role": p.get("role", ""),
                    "model": model, "provider": prov, "source": "hermes",
                    "enabled": True, "updated_at": int(time.time()),
                })
            data["stage_agents"] = {k: "default" if "default" in pnames else "" for k in STAGE_IDS}
        if not ai_team_bound():
            # 解绑模式才同步 Hermes 中真实存在的 profile 模型与 Gateway 状态
            by_name = {p["name"]: p for p in profiles}
            known = {a.get("id") for a in data["agents"] if isinstance(a, dict) and a.get("id")}
            for name, p in by_name.items():
                if name in known:
                    continue
                prov, model = split_model(p["model"])
                data["agents"].append({
                    "id": name, "display_name": p["display_name"] or name,
                    "hermes_profile": name, "role": p.get("role", ""),
                    "model": model, "provider": prov, "source": "hermes",
                    "enabled": True, "updated_at": int(time.time()),
                })
            for a in data["agents"]:
                p = by_name.get(a.get("hermes_profile") or a.get("id"))
                if p:
                    a["hermes_exists"] = True
                    a["gateway"] = p.get("gateway", "")
                    if not a.get("model") and p.get("model"):
                        prov, model = split_model(p["model"])
                        a["model"], a["provider"] = model, a.get("provider") or prov
                elif profiles:
                    a["hermes_exists"] = False
        if sync_registry_to_team(data, profiles) or not AGENTS_JSON.is_file():
            ops.atomic(AGENTS_JSON, json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data


def save_registry(data: dict[str, Any]) -> None:
    with AGENTS_LOCK:
        data["version"] = 1
        data["updated_at"] = int(time.time())
        ops.atomic(AGENTS_JSON, json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# 阶段 2B：流程策略与四环节模板（工程级）
# ---------------------------------------------------------------------------
FLOW_POLICY_JSON = DATA_DIR / "flow-policy.json"
FLOW_TEMPLATES_JSON = DATA_DIR / "flow-templates.json"
DEFAULT_FLOW_POLICY: dict[str, Any] = {
    "auto_complete": "manual",      # manual：四环节后人工验收；after_verify：④通过后自动完成
    "max_rounds": 3,                # 单卡最大轮次（含首轮），超出需 force=true 才能继续返工
    "pause_on_blocked": True,       # blocked 时自动生成提问，等待人工回复
    "stage_timeout_hint": 1800,     # 单阶段预期耗时（秒），用于界面超时提示
    # ③ 评审 / ④ 验收报告明确给出「不通过 / needs_changes / FAIL」时，自动退回上游重做
    "auto_return_on_reject": True,
    "auto_return_stage": "impl",    # 退回目标阶段；须早于触发判定的阶段
    # 评审口径：blocking_only=仅当报告列出「阻塞项（P0/P1 且实施可修）」>0 才退回，
    # 阻塞项=0 即使结论是 needs_changes 也判为「附条件通过」；strict=任何不通过都退回
    "review_mode": "blocking_only",
    "max_auto_returns": 2,          # 单卡自动退回次数上限（0=不限），超出转人工，避免来回空转
    # ④ 验收模式：light=平台规则层+最小输入+轻量模型抽检；full=沿用成员主用模型；skip=跳过 AI 验收直接人工
    "verify_mode": "light",
    "updated_at": 0,
}

def load_flow_policy() -> dict[str, Any]:
    p = dict(DEFAULT_FLOW_POLICY)
    try:
        if FLOW_POLICY_JSON.is_file():
            p.update(json.loads(FLOW_POLICY_JSON.read_text(encoding="utf-8")))
    except Exception as exc:
        raise ValueError("流程设置损坏，原文件已保留，请从备份恢复") from exc
    return p


def save_flow_policy(p: dict[str, Any]) -> dict[str, Any]:
    cur = load_flow_policy()
    cur.update(p)
    try:
        cur["max_rounds"] = max(1, min(20, int(cur.get("max_rounds") or 3)))
    except Exception:
        raise ValueError("max_rounds 必须是整数")
    if cur.get("auto_complete") not in ("manual", "after_verify"):
        raise ValueError("auto_complete 仅支持 manual 或 after_verify")
    cur["pause_on_blocked"] = bool(cur.get("pause_on_blocked", True))
    cur["auto_return_on_reject"] = bool(cur.get("auto_return_on_reject", True))
    target = str(cur.get("auto_return_stage") or "impl").strip()
    if target not in STAGE_IDS or STAGE_IDS.index(target) >= STAGE_IDS.index("verify"):
        raise ValueError("auto_return_stage 必须是 ③ 验收判定之前的阶段: " + target)
    cur["auto_return_stage"] = target
    if cur.get("review_mode") not in ("blocking_only", "strict"):
        raise ValueError("review_mode 仅支持 blocking_only（仅阻塞项退回）或 strict（严格）")
    if cur.get("verify_mode") not in ("light", "full", "skip"):
        raise ValueError("verify_mode 仅支持 light（轻量抽检）、full（主用模型全量）或 skip（跳过 AI 验收）")
    try:
        cur["max_auto_returns"] = max(0, min(20, int(cur.get("max_auto_returns", 2))))
    except Exception:
        raise ValueError("max_auto_returns 必须是整数")
    cur["updated_at"] = int(time.time())
    ops.atomic(FLOW_POLICY_JSON, json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    return cur


def load_flow_templates() -> list[dict[str, str]]:
    base = [{k: s[k] for k in ("id", "name", "hint", "role", "deliverable", "filename")}
            for s in STAGE_DEFS]
    try:
        if FLOW_TEMPLATES_JSON.is_file():
            saved = json.loads(FLOW_TEMPLATES_JSON.read_text(encoding="utf-8"))
            if isinstance(saved, list):
                by_id = {x.get("id"): x for x in saved if isinstance(x, dict)}
                for item in base:
                    if item["id"] in by_id:
                        for k in ("name", "hint", "role", "deliverable", "filename"):
                            if by_id[item["id"]].get(k):
                                value = str(by_id[item["id"]][k])
                                old = LEGACY_TEMPLATES[item["id"]][k]
                                if value != old and not (k == "deliverable" and
                                        value.startswith(old.split("，写入")[0] + "，写入项目文件夹并通过 kanban_complete")):
                                    item[k] = value
    except Exception as exc:
        raise ValueError("流程模板损坏，原文件已保留，请从备份恢复") from exc
    return base


def apply_flow_templates() -> None:
    """启动时把自定义模板应用到内存中的 STAGE_DEFS。"""
    for item in load_flow_templates():
        s = STAGE_BY_ID.get(item["id"])
        if s:
            for k in ("name", "hint", "role", "deliverable", "filename"):
                if item.get(k):
                    s[k] = item[k]


def save_flow_templates(items: list[dict[str, Any]]) -> list[dict[str, str]]:
    if not isinstance(items, list) or len(items) != len(STAGE_DEFS):
        raise ValueError("模板必须包含全部四个阶段")
    cleaned = []
    for item in items:
        sid = str(item.get("id") or "").strip()
        if sid not in STAGE_BY_ID:
            raise ValueError("未知阶段: " + sid)
        entry = {"id": sid}
        for k in ("name", "hint", "role", "deliverable", "filename"):
            v = str(item.get(k) or "").strip()
            if not v:
                raise ValueError(f"{sid} 的 {k} 不能为空")
            entry[k] = v
        if not FILENAME_RE.fullmatch(entry["filename"]):
            raise ValueError("产物文件名不合法: " + entry["filename"])
        cleaned.append(entry)
    if len({v["id"] for v in cleaned})!=len(cleaned) or len({v["filename"].casefold() for v in cleaned})!=len(cleaned):
        raise ValueError("阶段或交付文件名重复")
    ops.atomic(FLOW_TEMPLATES_JSON, json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    apply_flow_templates()
    return cleaned


# ---------------------------------------------------------------------------
# 本机 ai-team 执行通道与模块（泳道）配置
# ---------------------------------------------------------------------------
# 成员默认模型与 Hermes ai-team skill 的 scripts/team.py 常量保持一致。
# 工作台不修改用户原有 skill；switchable 表示「不改 skill 也能真正切模型」：
#   workbuddy -> 由 ai_team_runner 调用 WorkBuddy 内置 codebuddy -p，--model 可控
#   docs      -> ai_team_runner 直接拼 codex.exe 命令，-m 可控
#   code/review -> team.py 常量锁定并带前置校验，切换会被 skill 拒绝，故只允许登记、不允许切换
AI_TEAM_ROLES = ("docs", "code", "review", "workbuddy")
AI_TEAM_DEFAULT_MODELS = {
    "docs": "gpt-6.3-astra", "code": "deepseek-v4.1-flash",
    "review": "opencode/hy4-flash-free", "workbuddy": "hy4.1flash",
}
AI_TEAM_SWITCHABLE = {"docs": True, "code": False, "review": False, "workbuddy": True}
AI_TEAM_ROLE_LABELS = {
    "docs": "Codex · 策划文档", "code": "Reasonix · 实施开发",
    "review": "OpenCode plan · 代码评审", "workbuddy": "WorkBuddy CLI · 验收复核",
}


def normalize_role_models(raw: Any) -> dict[str, dict[str, Any]]:
    """规范化「成员模型方案」：每个成员一个主用模型 + 若干备用模型（人工切换时才用）。"""
    raw = raw if isinstance(raw, dict) else {}
    out: dict[str, dict[str, Any]] = {}
    for role in AI_TEAM_ROLES:
        item = raw.get(role) if isinstance(raw.get(role), dict) else {}
        # 兼容历史字段 workbuddy_model（旧版只有单个 WorkBuddy 模型）
        primary = str(item.get("model") or "").strip() or AI_TEAM_DEFAULT_MODELS[role]
        seen, fallbacks = {primary}, []
        for x in (item.get("fallbacks") or []):
            m = str(x).strip()[:80]
            if m and m not in seen:
                seen.add(m)
                fallbacks.append(m)
            if len(fallbacks) >= 6:
                break
        out[role] = {"model": primary[:80], "fallbacks": fallbacks,
                    "switchable": AI_TEAM_SWITCHABLE[role]}
    return out


def load_ai_team_config() -> dict[str, Any]:
    cfg = {"enabled": True, "docs_sandbox": "read-only", "timeout": 1800,
           "codex_bin_dir": "", "workbuddy_model": "hy4.1flash", "role_models": {},
           "bind_stages": True}
    try:
        if AI_TEAM_JSON.is_file():
            cfg.update(json.loads(AI_TEAM_JSON.read_text(encoding="utf-8-sig")))
    except Exception as e:
        raise ValueError("执行配置损坏，已停止读取，请从备份恢复") from e
    # 旧配置里的 workbuddy_model 作为 workbuddy 主模型的初始值
    legacy = dict(cfg.get("role_models") or {})
    wb_item = dict(legacy.get("workbuddy") or {})
    if not wb_item.get("model") and cfg.get("workbuddy_model"):
        wb_item["model"] = cfg["workbuddy_model"]
    if wb_item:
        legacy["workbuddy"] = wb_item
    cfg["role_models"] = normalize_role_models(legacy)
    cfg["workbuddy_model"] = cfg["role_models"]["workbuddy"]["model"]
    return cfg


def save_ai_team_config(cfg: dict[str, Any]) -> None:
    cfg = dict(cfg)
    cfg["role_models"] = normalize_role_models(cfg.get("role_models"))
    cfg["workbuddy_model"] = cfg["role_models"]["workbuddy"]["model"]
    ops.atomic(AI_TEAM_JSON, json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def ai_team_bound() -> bool:
    cfg = load_ai_team_config()
    return bool(cfg.get("enabled", True) and cfg.get("bind_stages", True))


def team_agent_entry(role: str, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """一个 ai-team 成员 = 工程级 Agent 池里的一个 Agent。"""
    cfg = cfg or load_ai_team_config()
    rm = cfg["role_models"][role]
    return {"id": role, "display_name": AI_TEAM_ROLE_LABELS[role],
            # Hermes 协调者 profile 只是派发载体，不作为另一套可选 Agent
            "hermes_profile": "default", "role": "", "model": rm["model"], "provider": "",
            "source": "ai-team", "enabled": True, "switchable": rm["switchable"],
            "fallbacks": list(rm["fallbacks"]), "updated_at": int(time.time())}


def bound_role_for_stage(stage_id: str, board: str = "") -> str:
    """环节当前实际执行的成员：先读项目级四环节分配，未配置才继承工程级默认。

    Agent 池（有哪些成员、各自模型）是工程级共用的；但「哪个环节由谁执行」按项目独立，
    改 A 项目的验收成员不会影响 B 项目。
    """
    fallback = AI_TEAM_ROLE_BY_STAGE.get(stage_id, "")
    if not ai_team_bound():
        return fallback
    aid = stage_agents_for(board).get(stage_id) or ""
    return aid if aid in AI_TEAM_ROLES else fallback


def sync_registry_to_team(data: dict[str, Any], profiles: list[dict[str, Any]]) -> bool:
    """把工程级 Agent 池收敛成单一体系；被移出的条目存 hidden_agents，可无损还原。"""
    agents = [a for a in data.get("agents", []) if isinstance(a, dict) and a.get("id")]
    hidden = {a["id"]: a for a in data.get("hidden_agents", [])
             if isinstance(a, dict) and a.get("id")}
    bound, changed = ai_team_bound(), False
    if bound:
        for a in agents:
            if a.get("source") != "ai-team":
                hidden[a["id"]] = a
                changed = True
        agents = [a for a in agents if a.get("source") == "ai-team"]
        cfg = load_ai_team_config()
        by_id = {a["id"]: a for a in agents}
        ordered = []
        for role in AI_TEAM_ROLES:
            ent = by_id.get(role) or hidden.pop(role, None)
            if ent is None:
                changed = True
            ent = dict(ent or team_agent_entry(role, cfg))
            fresh = team_agent_entry(role, cfg)
            for k in ("display_name", "hermes_profile", "model", "provider",
                      "source", "switchable", "fallbacks"):
                if ent.get(k) != fresh.get(k):
                    ent[k] = fresh[k]
                    changed = True
            ent.setdefault("role", "")
            ent.setdefault("enabled", True)
            ordered.append(ent)
        agents = ordered
    else:
        for a in agents:
            if a.get("source") == "ai-team":
                hidden[a["id"]] = a
                changed = True
        agents = [a for a in agents if a.get("source") != "ai-team"]
        have = {a["id"] for a in agents}
        for name in [p["name"] for p in profiles]:
            if name in hidden and name not in have:
                agents.append(hidden.pop(name))
                have.add(name)
                changed = True
        if not agents and profiles:
            for p in profiles:
                prov, model = split_model(p["model"])
                agents.append({"id": p["name"], "display_name": p["display_name"] or p["name"],
                               "hermes_profile": p["name"], "role": p.get("role", ""),
                               "model": model, "provider": prov, "source": "hermes",
                               "enabled": True, "updated_at": int(time.time())})
            changed = True
    data["agents"] = agents
    data["hidden_agents"] = list(hidden.values())
    stage_agents = data.setdefault("stage_agents", {})
    valid = {a["id"] for a in agents}
    first = next(iter(valid), "")
    for k in STAGE_IDS:
        stage_agents.setdefault(k, "")
        if stage_agents[k] in valid:
            continue
        stage_agents[k] = (AI_TEAM_ROLE_BY_STAGE[k] if bound and AI_TEAM_ROLE_BY_STAGE[k] in valid
                          else first)
        changed = True
    if changed:
        data["version"] = 1
        data["updated_at"] = int(time.time())
    return changed


def stage_runtime(stage_id: str, board: str = "") -> dict[str, Any]:
    """ai-team 通道启用时，把阶段映射到该项目四环节分配所选的本机成员。"""
    if stage_id not in STAGE_IDS or not ai_team_bound():
        return {}
    role = bound_role_for_stage(stage_id, board)
    return {"kind": "ai-team", "role": role, "tool": AI_TEAM_ROLE_LABELS[role],
            "deliverable_file": STAGE_BY_ID[stage_id]["filename"]}


def role_model_options(role: str) -> list[str]:
    rm = load_ai_team_config()["role_models"].get(role) or {}
    return [rm.get("model") or ""] + list(rm.get("fallbacks") or [])


QUOTA_MARKERS = ("额度", "积分不足", "余额不足", "quota", "insufficient_quota",
                 "rate limit", "rate_limit", "429", "credit", "token 用尽", "用量已超出")


def looks_like_quota(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in QUOTA_MARKERS)


def _find_codex_bin() -> Path | None:
    return codex_directory(load_ai_team_config().get("codex_bin_dir", ""))


def _find_workbuddy_cli(cfg: dict[str, Any]) -> Path:
    """状态面板显示真实执行入口：内置 codebuddy CLI 脚本，而非桌面端 exe。"""
    raw = str(cfg.get("workbuddy_cli") or "").strip()
    if raw and Path(raw).is_file():
        return Path(raw)
    roots = [Path("D:/Software/WorkBuddy"),
             Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "WorkBuddy",
             Path("C:/Program Files/WorkBuddy")]
    bin_dir = str(cfg.get("workbuddy_bin_dir") or "").strip()
    if bin_dir:
        roots.insert(0, Path(bin_dir))
    for root in roots:
        if not root.is_dir():
            continue
        cands = sorted(root.glob("versions/*/resources/app.asar.unpacked/cli/bin/codebuddy"),
                       key=lambda p: p.parts[-3], reverse=True)
        if cands:
            return cands[0]
        for name in ("codebuddy", "codebuddy.cmd", "cbc", "cbc.cmd"):
            p = root / "bin" / name
            if p.is_file():
                return p
    return Path("")


def ai_team_status(deep: bool = False) -> dict[str, Any]:
    cfg = load_ai_team_config()
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    codex_dir = _find_codex_bin()
    reasonix = reasonix_cli(local)
    opencode = local / "Programs" / "@opencode-aidesktop" / "resources" / "opencode-cli.exe"
    wb = _find_workbuddy_cli(cfg)
    rm = cfg["role_models"]
    members = [
        {"role": "docs", "label": "Codex · 策划文档",
         "ok": bool(codex_dir), "path": str(codex_dir / "codex.exe") if codex_dir else ""},
        {"role": "code", "label": "Reasonix · 实施开发",
         "ok": bool(reasonix and reasonix.is_file()), "path": str(reasonix)},
        {"role": "review", "label": "OpenCode plan · 代码评审",
         "ok": opencode.is_file(), "path": str(opencode)},
        {"role": "workbuddy", "label": "WorkBuddy CLI · 验收复核",
         "ok": wb.is_file(), "path": str(wb)},
    ]
    for m in members:
        item = rm[m["role"]]
        m["model"] = item["model"]
        m["fallbacks"] = item["fallbacks"]
        m["switchable"] = item["switchable"]
        m["lock_reason"] = "" if item["switchable"] else "模型由 ai-team skill 的 team.py 常量锁定并带前置校验，工作台不代改 skill"
    for m in members:
        if not m["ok"]:
            m["reason"] = ("未找到 codex.exe，请核对 Codex 安装路径" if m["role"] == "docs"
                           else "未找到本机运行时")
    out = {"ok": True, "ready": all(m["ok"] for m in members), "enabled": cfg.get("enabled", True),
           "docs_sandbox": cfg.get("docs_sandbox", "read-only"), "timeout": cfg.get("timeout", 1800),
           "codex_bin_dir": str(codex_dir or ""), "runner": str(AI_TEAM_RUNNER),
           "bind_stages": bool(cfg.get("bind_stages", True)),
           "bound": bool(cfg.get("enabled", True) and cfg.get("bind_stages", True)),
           "members": members, "role_models": rm}
    if deep:
        def _probe(cmd: list[str], timeout: int = 60, limit: int = 400) -> str:
            try:
                p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=timeout)
                return ((p.stdout or "") + (p.stderr or "")).strip()[:limit]
            except Exception as e:
                return f"{type(e).__name__}: {e}"

        checks: dict[str, Any] = {}
        if codex_dir:
            checks["codex"] = _probe([str(codex_dir / "codex.exe"), "--version"])
        if reasonix and reasonix.is_file():
            checks["reasonix"] = _probe([str(reasonix), "doctor", "--json"])
        if opencode.is_file():
            models = _probe([str(opencode), "models"], timeout=90, limit=100000)
            checks["opencode_free"] = "opencode/hy4-flash-free" in models
        out["checks"] = checks
    return out


def load_modules() -> list[str]:
    try:
        if MODULES_JSON.is_file():
            d = json.loads(MODULES_JSON.read_text(encoding="utf-8"))
            ms = list(dict.fromkeys([str(x).strip() for x in (d.get("modules") or []) if str(x).strip()]))
            if "未分类" not in ms:
                ms.insert(0, "未分类")
            if ms:
                return ms
    except Exception:
        pass
    return list(DEFAULT_MODULES)


def save_modules(ms: list[str]) -> list[str]:
    clean = list(dict.fromkeys([str(x).strip() for x in ms if str(x).strip()]))
    if "未分类" not in clean:
        clean.insert(0, "未分类")
    ops.atomic(MODULES_JSON, json.dumps({"version": 1, "modules": clean}, ensure_ascii=False, indent=2), encoding="utf-8")
    return clean


CREDENTIAL_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]*_API_KEY$")


def profile_home(profile: str) -> Path:
    """Hermes profile 的凭证/配置目录；default 就是 HERMES_HOME 本身。"""
    return HERMES_HOME if profile == "default" else HERMES_HOME / "profiles" / profile


def known_credential_keys() -> list[str]:
    """列出本机可用模型凭证的键名（绝不返回明文值）。"""
    names: set[str] = set()
    auth = HERMES_HOME / "auth.json"
    if auth.is_file():
        try:
            pool = json.loads(auth.read_text(encoding="utf-8")).get("credential_pool") or {}
            for items in pool.values():
                for item in items or []:
                    if not isinstance(item, dict):
                        continue
                    lbl = str(item.get("label") or item.get("source") or "").strip()
                    if lbl.startswith("env:"):
                        lbl = lbl[4:]
                    if CREDENTIAL_ENV_RE.fullmatch(lbl):
                        names.add(lbl)
        except Exception:
            pass
    for key in os.environ:
        if CREDENTIAL_ENV_RE.fullmatch(key) and os.environ.get(key, "").strip():
            names.add(key)
    return sorted(names)


def credential_status(profile: str) -> dict[str, Any]:
    """检查某个 profile 是否已具备本机已知的模型凭证。"""
    keys = known_credential_keys()
    home = profile_home(profile)
    envp = home / ".env"
    text = ""
    if envp.is_file():
        try:
            text = envp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            pass
    present = {m.group(1) for m in re.finditer(r"(?m)^\s*([A-Z][A-Z0-9_]*_API_KEY)\s*=", text)}
    # default 的凭证由 auth.json 凭证池托管，无需写 .env
    if profile == "default":
        present |= set(keys)
    missing = [k for k in keys if k not in present]
    return {
        "ready": not missing,
        "profile_home": str(home),
        "known": keys,
        "present": sorted(present & set(keys)),
        "missing": missing,
    }


def sync_profile_credentials(profile: str) -> dict[str, Any]:
    """把本机可见的模型凭证写入指定 profile 的 .env（Hermes 按 profile 隔离 auth）。

    明文只在本机后端流转，绝不进入 API 响应或前端。
    """
    home = profile_home(profile)
    if not home.is_dir():
        raise FileNotFoundError("Hermes Profile 目录不存在: " + str(home))
    envp = home / ".env"
    lines = envp.read_text(encoding="utf-8", errors="replace").splitlines() if envp.is_file() else []
    available = {k: os.environ.get(k, "").strip() for k in known_credential_keys()}
    available = {k: v for k, v in available.items() if v}
    out: list[str] = []
    written: set[str] = set()
    for line in lines:
        m = re.match(r"^\s*([A-Z][A-Z0-9_]*_API_KEY)\s*=", line)
        if m and m.group(1) in available:
            key = m.group(1)
            if key not in written:
                out.append(f"{key}={available[key]}")
                written.add(key)
            continue
        out.append(line)
    for key, val in available.items():
        if key not in written:
            out.append(f"{key}={val}")
            written.add(key)
    if written:
        ops.atomic(envp, "\n".join(out) + "\n", encoding="utf-8")
    return {"synced": sorted(written), "status": credential_status(profile)}


def resolve_stage_agent(stage_id: str, board: str = "") -> dict[str, Any]:
    reg = load_registry()
    aid = stage_agents_for(board).get(stage_id) or ""
    agents = [a for a in reg["agents"] if a.get("enabled", True)]
    found = next((a for a in agents if a.get("id") == aid), None)
    if not found:
        found = next((a for a in agents if (a.get("hermes_profile") or a.get("id")) in {"default"}), None)
    if not found and agents:
        found = agents[0]
    if not found:
        raise ValueError("工程级 Agent 池为空，请先在「Agent 与阶段」配置至少一个 Agent")
    out = dict(found)
    # 已有手工登记的 runtime 优先；否则按 ai-team 通道配置动态绑定本机成员
    bound = stage_runtime(stage_id, board)
    if bound and not (out.get("runtime") or {}).get("kind"):
        out["runtime"] = bound
    return out


def discover_installed_agents() -> list[dict[str, Any]]:
    """扫描本机已安装的 Agent 运行时与 Hermes 官方导入源。"""
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA", ""))
    candidates = [
        ("claude-code", "Claude Code", home / ".claude", "hermes import-agent claude-code",
         "从 ~/.claude 导入 CLAUDE.md、MCP、技能与权限规则"),
        ("codex", "OpenAI Codex CLI", home / ".codex", "hermes import-agent codex",
         "从 ~/.codex 导入 AGENTS.md、MCP、记忆与技能"),
        ("cursor", "Cursor", home / ".cursor", "hermes import-agent cursor",
         "从 ~/.cursor 导入规则与 MCP 配置"),
        ("openclaw", "OpenClaw", home / ".openclaw", "hermes import-agent openclaw",
         "从 ~/.openclaw 导入完整 Agent 配置"),
    ]
    out = []
    for kind, label, path, cmd, desc in candidates:
        if path.exists():
            out.append({"kind": kind, "label": label, "path": str(path),
                        "command": cmd, "description": desc, "imported": False})
    # OpenCode Desktop（Electron，尚不在官方 import-agent 支持列表）
    opencode_dir = appdata / "ai.opencode.desktop"
    if opencode_dir.is_dir():
        out.append({"kind": "opencode", "label": "OpenCode Desktop", "path": str(opencode_dir),
                    "command": "", "description": "已安装桌面端；可在 Agent 配置中手动登记模型端点",
                    "imported": False})
    profiles = list_agents()
    out.insert(0, {"kind": "hermes-profile", "label": f"Hermes Profile（{len(profiles)} 个）",
                   "path": str(HERMES_HOME), "command": "hermes profile list",
                   "description": "Hermes 可直接调度的执行身份，已自动同步到工程级 Agent 池",
                   "imported": True})
    return out


def list_skills(force: bool = False) -> list[dict[str, str]]:
    if force:
        skills = _scan_skills()
        d = dict(scan_cache_read() or {})
        d.update({"skills": skills, "ts": time.time()})
        scan_cache_write(d)
        return skills
    d = scan_cache_read() or {}
    refresh_scan_async()
    return d.get("skills") or []


def list_mcp(force: bool = False) -> list[dict[str, str]]:
    if force:
        mcp = _scan_mcp()
        d = dict(scan_cache_read() or {})
        d.update({"mcp": mcp, "ts": time.time()})
        scan_cache_write(d)
        return mcp
    d = scan_cache_read() or {}
    refresh_scan_async()
    return d.get("mcp") or []


def project_agents(slug: str) -> dict[str, Any]:
    with wb_connect() as c:
        r = c.execute("SELECT * FROM project_agents WHERE board_slug=?", (slug,)).fetchone()
    if not r:
        return {"board_slug": slug, "default_agent": "", "stage_agents": {},
                "team_stage_agents": {}, "team_configured": False}
    try:
        stages = json.loads(r["stage_agents"] or "{}")
    except Exception:
        stages = {}
    try:
        team = json.loads(r["team_stage_agents"] or "{}")
    except Exception:
        team = {}
    if not isinstance(team, dict):
        team = {}
    return {"board_slug": slug, "default_agent": r["default_agent"] or "", "stage_agents": stages,
            "team_stage_agents": team, "team_configured": bool(team)}


def stage_agents_for(board: str = "") -> dict[str, str]:
    """四环节生效的 Agent 分配：项目级优先，未单独配置的项目继承工程级默认。

    工程级 data/agents.json 的 stage_agents 退为「新项目默认分配」，不再直接驱动具体项目。
    """
    reg = load_registry()
    base = {k: str((reg.get("stage_agents") or {}).get(k) or "") for k in STAGE_IDS}
    if not board:
        return base
    own = project_agents(board)["team_stage_agents"]
    valid = {a.get("id") for a in reg["agents"]}
    out = dict(base)
    for k in STAGE_IDS:
        v = str(own.get(k) or "").strip()
        if v and v in valid:
            out[k] = v
    return out


def save_project_stage_agents(slug: str, stages: dict[str, Any]) -> dict[str, str]:
    """只写一个项目的四环节分配，不动工程级默认、不影响其他项目。"""
    reg = load_registry()
    valid = {a.get("id") for a in reg["agents"]}
    clean = {k: str(stages.get(k) or "").strip() for k in STAGE_IDS}
    for k, v in clean.items():
        if v and v not in valid:
            raise ValueError("未知 Agent: " + v)
    with wb_connect() as c:
        c.execute("INSERT INTO project_agents(board_slug,default_agent,stage_agents,"
                  "team_stage_agents,updated_at) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(board_slug) DO UPDATE SET "
                  "team_stage_agents=excluded.team_stage_agents,updated_at=excluded.updated_at",
                  (slug, "", "{}", json.dumps(clean, ensure_ascii=False), int(time.time())))
    return stage_agents_for(slug)


def default_agent(slug: str) -> str:
    return project_agents(slug)["default_agent"] or resolve_stage_agent("plan", slug).get("hermes_profile") or "default"


def project_local_skills(slug: str) -> list[dict[str, str]]:
    workdir = project_workdir(slug)
    if not workdir:
        return []
    found = []
    for rel in (".hermes/skills", ".agents/skills"):
        root = Path(workdir) / rel
        if not root.is_dir():
            continue
        for d in sorted(root.iterdir()):
            if d.is_dir():
                found.append({"name": d.name, "dir": rel, "path": str(d),
                              "has_skill_md": (d / "SKILL.md").is_file()})
    return found


def board_prefix(slug: str, default_name: str) -> str:
    with wb_connect() as c:
        row = c.execute("SELECT prefix FROM project_meta WHERE board_slug=?", (slug,)).fetchone()
        if row:
            return row["prefix"]
    if slug == "wb-verify":
        return "WB"
    return "".join(ch for ch in default_name.upper() if ch.isalpha())[:4] or "TASK"


def ensure_issue_meta(slug: str, task_id: str, title: str = "") -> dict[str, Any]:
    """为每张业务卡补上 Jira 风格编号/模块/优先级，不改动 Hermes 表。"""
    with wb_connect() as c:
        row = c.execute(
            "SELECT * FROM issue_meta WHERE board_slug=? AND task_id=?", (slug, task_id)
        ).fetchone()
        if row:
            return dict(row)
        prefix = board_prefix(slug, slug)
        with kanban_connect(slug) as kc:
            ts_row = kc.execute("SELECT created_at FROM tasks WHERE id=?", (task_id,)).fetchone()
            older_ids = (
                {r["id"] for r in kc.execute("SELECT id FROM tasks WHERE created_at < ?", (ts_row["created_at"],))}
                if ts_row else set()
            )
        ts = int(ts_row["created_at"]) if ts_row else int(time.time())
        known = [r["task_id"] for r in c.execute(
            "SELECT task_id FROM issue_meta WHERE board_slug=?", (slug,)
        )]
        seq = sum(1 for tid in known if tid in older_ids) + 1
        while c.execute("SELECT 1 FROM issue_meta WHERE board_slug=? AND seq=?", (slug, seq)).fetchone():
            seq += 1
        module = infer_module(title)
        issue_key = f"{prefix}-{seq}"
        c.execute(
            "INSERT INTO issue_meta(board_slug,task_id,seq,issue_key,module,priority_label,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (slug, task_id, seq, issue_key, module, "中", ts),
        )
        return {
            "board_slug": slug, "task_id": task_id, "seq": seq, "issue_key": issue_key,
            "module": module, "priority_label": "中", "created_at": ts,
        }


def infer_module(title: str) -> str:
    t = (title or "").lower()
    if any(k in t for k in ["[p0]", "verify", "验证", "reconcil", "阶段 0"]):
        return "集成验证"
    if any(k in t for k in ["测试", "验收用例", "acceptance", "qa"]):
        return "测试"
    if any(k in t for k in ["策划", "规则", "需求", "rules", "design"]):
        return "策划"
    if any(k in t for k in ["客户端", "ui", "前端"]):
        return "客户端"
    if any(k in t for k in ["服务端", "server", "接口", "api"]):
        return "服务端"
    return "未分类"


# ---------------------------------------------------------------------------
# Hermes Kanban 读取
# ---------------------------------------------------------------------------
def board_dir(slug: str) -> Path:
    if not SLUG_RE.fullmatch(slug):
        raise ValueError("非法看板标识")
    d = BOARDS_DIR / slug
    if not d.is_dir() or not (d / "kanban.db").is_file():
        raise FileNotFoundError(f"看板不存在: {slug}")
    return d


@contextmanager
def kanban_connect(slug: str):
    conn = sqlite3.connect(f"file:{(board_dir(slug) / 'kanban.db').as_posix()}?mode=ro", uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def list_boards() -> list[dict[str, Any]]:
    if not BOARDS_DIR.is_dir():
        return []
    out = []
    for d in sorted(BOARDS_DIR.iterdir()):
        if not d.is_dir() or d.name.startswith("_") or not (d / "kanban.db").is_file():
            continue
        meta: dict[str, Any] = {}
        if (d / "board.json").is_file():
            try:
                meta = json.loads((d / "board.json").read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        # Hermes `boards rm` 是归档：目录里只留 archived tombstone，不应再作为项目出现
        if meta.get("archived"):
            continue
        slug = d.name
        with kanban_connect(slug) as c:
            counts = {}
            for r in c.execute("SELECT status, COUNT(*) n FROM tasks GROUP BY status"):
                counts[r["status"]] = r["n"]
            total = sum(counts.values())
        with wb_connect() as w:
            synthetic = w.execute("SELECT COUNT(*) FROM flow_cards WHERE board_slug=? AND root_task_id LIKE 'wb_%'",
                                  (slug,)).fetchone()[0]
            legacy = w.execute("SELECT COUNT(*) FROM flow_cards WHERE board_slug=? AND root_task_id NOT LIKE 'wb_%'",
                               (slug,)).fetchone()[0]
            hidden = w.execute("SELECT COUNT(*) FROM flow_attempts WHERE board_slug=?", (slug,)).fetchone()[0]
        out.append({
            "slug": slug,
            "name": meta.get("name") or slug,
            "description": meta.get("description") or "",
            "prefix": board_prefix(slug, meta.get("name") or slug),
            "workdir": (meta.get("default_workdir") or "").strip() or project_workdir(slug),
            "scope": project_scope(slug),
            "counts": counts,
            "total": max(0, total - hidden - legacy) + synthetic,
            "archived": bool(meta.get("archived")),
        })
    return out


# ---------------------------------------------------------------------------
# 项目（分组）归档移除与恢复
# Hermes `kanban boards rm` 默认归档：把看板数据移到 boards/_archived/<slug>-<ts>/，
# 原位置只留 archived tombstone；只有 --delete 才硬删，本工具不使用它。
# 工作台自有元数据（workbench.db）按项目保留，恢复后自动重新可见。
# ---------------------------------------------------------------------------
ARCHIVED_DIR = BOARDS_DIR / "_archived"


def board_snapshots(slug: str) -> list[Path]:
    """该项目的可恢复归档快照（含 kanban.db 的目录，按时间从旧到新）。"""
    if not ARCHIVED_DIR.is_dir():
        return []
    out: list[Path] = []
    for d in ARCHIVED_DIR.iterdir():
        if not d.is_dir() or not (d / "kanban.db").is_file():
            continue
        m = re.match(r"^(.+)-(\d{9,12})$", d.name)
        if (m and m.group(1) == slug) or d.name == slug:
            out.append(d)
    return sorted(out, key=lambda p: p.name)


def archived_boards() -> list[dict[str, Any]]:
    """列出归档区里还能恢复的项目。"""
    if not ARCHIVED_DIR.is_dir():
        return []
    slugs: set[str] = set()
    for d in ARCHIVED_DIR.iterdir():
        if not d.is_dir() or not (d / "kanban.db").is_file():
            continue
        m = re.match(r"^(.+)-(\d{9,12})$", d.name)
        s = m.group(1) if m else d.name
        if SLUG_RE.fullmatch(s):
            slugs.add(s)
    out = []
    for slug in sorted(slugs):
        snap = board_snapshots(slug)[-1]
        meta: dict[str, Any] = {}
        try:
            meta = json.loads((snap / "board.json").read_text(encoding="utf-8"))
        except Exception:
            pass
        with wb_connect() as c:
            cards = c.execute(
                "SELECT COUNT(*) FROM flow_cards WHERE board_slug=? AND root_task_id LIKE 'wb_%'",
                (slug,)).fetchone()[0]
        m = re.match(r"^.+?-(\d{9,12})$", snap.name)
        out.append({
            "slug": slug, "name": meta.get("name") or slug,
            "description": meta.get("description") or "",
            "workdir": meta.get("default_workdir") or "",
            "archived_at": int(m.group(1)) if m else 0,
            "snapshot": snap.name, "cards": cards,
            "restore_ready": not (BOARDS_DIR / slug / "kanban.db").is_file(),
        })
    return out


def archive_board(slug: str) -> str:
    board_dir(slug)
    if len(list_boards()) <= 1:
        raise ValueError("至少保留一个项目，不能移除最后一个")
    code, out = run_hermes(["kanban", "boards", "rm", slug], timeout=90)
    if code != 0:
        raise ValueError(out or "项目归档失败")
    return out.strip()[:300]


def restore_board(slug: str) -> str:
    """从归档快照恢复项目。全程只移动文件，不删除、不覆盖任何已有数据。"""
    if not SLUG_RE.fullmatch(slug):
        raise ValueError("非法看板标识")
    live = BOARDS_DIR / slug
    if (live / "kanban.db").is_file():
        raise ValueError("该项目已有活跃数据，不能重复恢复")
    snaps = board_snapshots(slug)
    if not snaps:
        raise FileNotFoundError(f"没有找到项目 {slug} 的可恢复归档数据")
    snap = snaps[-1]
    live.mkdir(parents=True, exist_ok=True)
    tomb = live / "board.json"
    if tomb.is_file():
        bak = live / "board.json.archived-tombstone"
        if bak.is_file():
            bak = live / f"board.json.tombstone-{int(time.time())}"
        tomb.rename(bak)
    for item in snap.iterdir():
        dst = live / item.name
        if dst.exists():
            continue
        shutil.move(str(item), str(dst))
    mf = live / "board.json"
    meta = json.loads(mf.read_text(encoding="utf-8")) if mf.is_file() else {"slug": slug, "name": slug}
    meta["archived"] = False
    ops.atomic(mf, json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return snap.name


def attempt_metrics(slug: str, native_task_id: str) -> dict[str, Any]:
    """计算单次执行耗时：直连执行读 flow_attempts，历史 Hermes 任务读 kanban 记录。"""
    if str(native_task_id).startswith(DIRECT_EXEC_PREFIX):
        try:
            with wb_connect() as c:
                r = c.execute("SELECT created_at,ended_at FROM flow_attempts WHERE board_slug=? AND native_task_id=?",
                              (slug, native_task_id)).fetchone()
            if not r:
                return {"elapsed_seconds": 0, "run_count": 0}
            end = r["ended_at"] or int(time.time())
            return {"elapsed_seconds": max(0, int(end - (r["created_at"] or end))), "run_count": 1}
        except Exception:
            return {"elapsed_seconds": 0, "run_count": 0}
    try:
        with kanban_connect(slug) as c:
            r = c.execute("SELECT created_at,started_at,completed_at FROM tasks WHERE id=?",
                          (native_task_id,)).fetchone()
            runs = list(c.execute("SELECT started_at,ended_at FROM task_runs WHERE task_id=?",
                                  (native_task_id,)))
        if not r:
            return {"elapsed_seconds": 0, "run_count": 0}
        starts = [x for x in [r["started_at"]] + [x["started_at"] for x in runs] if x]
        ends = [x for x in [r["completed_at"]] + [x["ended_at"] for x in runs] if x]
        start = min(starts) if starts else r["created_at"]
        end = max(ends) if ends else (int(time.time()) if r["completed_at"] is None else r["created_at"])
        return {"elapsed_seconds": max(0, int(end - start)), "run_count": len(runs)}
    except Exception:
        return {"elapsed_seconds": 0, "run_count": 0}


def flow_info(slug: str, root_id: str, include_checks: bool = False) -> dict[str, Any]:
    with wb_connect() as c:
        card = c.execute("SELECT * FROM flow_cards WHERE board_slug=? AND root_task_id=?",
                         (slug, root_id)).fetchone()
        attempts = [dict(r) for r in c.execute(
            "SELECT * FROM flow_attempts WHERE board_slug=? AND root_task_id=? ORDER BY id",
            (slug, root_id))]
        events = [dict(r) for r in c.execute(
            "SELECT * FROM flow_events WHERE board_slug=? AND root_task_id=? ORDER BY id DESC LIMIT 30",
            (slug, root_id))]
    if not card:
        return {"mode": "legacy", "stage": "", "stage_status": "", "round": 0,
                "current_task_id": "", "current_agent": "", "blocked_reason": "",
                "attempts": [], "events": []}
    d = dict(card)
    d["mode"] = "flow"
    d["project_name"] = board_display_name(slug)
    d["module"] = d.get("module") or "未分类"
    d["issue_key"] = ensure_issue_meta(slug, root_id, d.get("title") or "")["issue_key"]
    d["artifact_dir"] = str(stage_project_dir(slug, d["module"], d["issue_key"]))
    for a in attempts:
        a.pop("dispatch", None)
        if a["native_task_id"].startswith(DIRECT_EXEC_PREFIX):
            a.update(elapsed_seconds=max(0, int(a["ended_at"] or time.time()) - a["created_at"]), run_count=1)
        else:
            a.update(attempt_metrics(slug, a["native_task_id"]))
    if include_checks:
        with wb_connect() as c:
            prices=ops.policy(c,slug).get("prices",{})
            q=quality.get(c,slug,root_id)
            if q:
                d["quality"]={**{k:v for k,v in q.items() if k!="config"}, "moves":quality.history(c,slug,root_id)}
        for a in attempts:
            e=json.loads(a.get("checks") or "{}")
            a["cost"]=ops.cost(e,prices.get(a["model"]))
            a["advice"]=ops.failure(a.get("error") or a["summary"]) if a["decision"] in ("fail","invalid","rejected","interrupted") else ""
        d["execution"] = jobs.status(d.get("current_task_id"))
        d["calls"] = sum(json.loads(a.get("checks") or "{}").get("calls", int(not a["native_task_id"].startswith("local:"))) for a in attempts)
        d["stage_usage"] = acceptance.totals(attempts)
        d["tokens"] = sum(t["tokens"] for t in d["stage_usage"].values()) if any(t["measured"] for t in d["stage_usage"].values()) else None
    if not include_checks:
        for attempt in attempts:
            attempt.pop("checks", None)
    d["attempts"] = attempts
    d["events"] = events
    d["total_elapsed_seconds"] = sum(a.get("elapsed_seconds") or 0 for a in attempts)
    d["policy"] = load_flow_policy()
    # --- 成员模型方案：给「额度用完 → 人工切换模型」提供可操作信息 ---
    stage = d.get("stage") or ""
    role = bound_role_for_stage(stage, slug)
    d["role"] = role
    d["model_switchable"] = bool(role and stage_runtime(stage, slug) and AI_TEAM_SWITCHABLE.get(role))
    d["model_options"] = role_model_options(role) if role else []
    cur = next((a for a in reversed(attempts) if a["stage"] == stage), None)
    d["current_model"] = (cur or {}).get("model") or (d["model_options"][0] if d["model_options"] else "")
    d["quota_hint"] = looks_like_quota(" ".join([
        str(d.get("blocked_reason") or ""), str(d.get("waiting_question") or ""),
        str((cur or {}).get("summary") or ""), str((cur or {}).get("error") or "")]))
    return d


def board_activity(slug: str) -> dict[str, Any]:
    """按「分组 → Agent 执行记录 → 产物」汇总项目下的全部工作留痕。

    不论哪个 Agent 执行，派发都写 flow_attempts.module 与统一归档目录，
    因此这里能给所有已配置 Agent 一份统一的项目/分组视图。
    """
    with wb_connect() as c:
        cards = {r["root_task_id"]: dict(r) for r in c.execute(
            "SELECT root_task_id,title,module FROM flow_cards WHERE board_slug=?", (slug,))}
        keys = {r["task_id"]: r["issue_key"] for r in c.execute(
            "SELECT task_id,issue_key FROM issue_meta WHERE board_slug=?", (slug,))}
        rows = c.execute(
            "SELECT * FROM flow_attempts WHERE board_slug=? ORDER BY id DESC LIMIT 80", (slug,)).fetchall()
    by_mod: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        a = dict(r)
        a.pop("dispatch", None)
        a.pop("checks", None)
        card = cards.get(a["root_task_id"], {})
        mod = a.get("module") or card.get("module") or "未分类"
        key = keys.get(a["root_task_id"]) or a["root_task_id"]
        arts = stage_artifacts(slug, a["native_task_id"])
        a.update({
            "module": mod,
            "issue_key": key,
            "title": card.get("title") or "",
            "artifact_dir": str(stage_project_dir(slug, mod, key)),
            "artifacts": [{"filename": x["filename"], "path": x["path"]} for x in arts[:4]],
        })
        by_mod.setdefault(mod, []).append(a)
    return {
        "ok": True,
        "project": board_display_name(slug),
        "workdir": project_workdir(slug),
        "modules": [{"module": m, "attempts": v} for m, v in by_mod.items()],
    }


def serialize_task(slug: str, r: sqlite3.Row, c: sqlite3.Connection) -> dict[str, Any]:
    meta = ensure_issue_meta(slug, r["id"], r["title"])
    runs = [dict(x) for x in c.execute(
        "SELECT id,status,profile,outcome,summary,error,started_at,ended_at,claim_lock,claim_expires,"
        "worker_pid,last_heartbeat_at FROM task_runs WHERE task_id=? ORDER BY id", (r["id"],)
    )]
    atts = [dict(x) for x in c.execute(
        "SELECT id,filename,size,uploaded_by,created_at FROM task_attachments WHERE task_id=? ORDER BY id",
        (r["id"],)
    )]
    event_count = c.execute(
        "SELECT COUNT(*) FROM task_events WHERE task_id=?", (r["id"],)
    ).fetchone()[0]
    parents = [x["parent_id"] for x in c.execute(
        "SELECT parent_id FROM task_links WHERE child_id=?", (r["id"],)
    )]
    status = r["status"]
    fi = flow_info(slug, r["id"])
    if fi["mode"] == "flow":
        if fi["stage_status"] == "blocked":
            column = "parked"
        else:
            column = fi["stage"] if fi["stage"] in STAGE_IDS or fi["stage"] in ("human", "done") else "triage"
    else:
        column = LEGACY_COLUMN.get(status, "todo")
    return {
        "id": r["id"], "issue_key": meta["issue_key"], "module": meta["module"],
        "priority_label": meta["priority_label"], "title": r["title"], "body": r["body"] or "",
        "status": status, "status_label": STATUS_LABEL.get(status, status),
        "column": column, "assignee": r["assignee"] or "default", "priority": r["priority"] or 0,
        "result": r["result"] or "", "idempotency_key": r["idempotency_key"] or "",
        "model_override": r["model_override"] or "", "provider_override": r["provider_override"] or "",
        "workspace_kind": r["workspace_kind"] or "scratch", "workspace_path": r["workspace_path"] or "",
        "created_at": r["created_at"], "started_at": r["started_at"], "completed_at": r["completed_at"],
        "last_failure_error": r["last_failure_error"] or "",
        "block_kind": r["block_kind"] or "", "consecutive_failures": r["consecutive_failures"] or 0,
        "runs": runs, "attachments": atts, "event_count": event_count, "parents": parents,
        "run_count": len(runs), "flow": fi,
    }


def backfill_issue_meta(slug: str) -> None:
    with kanban_connect(slug) as c:
        rows = c.execute("SELECT id,title FROM tasks ORDER BY created_at ASC, id ASC").fetchall()
    with wb_connect() as w:
        known = {r[0] for r in w.execute("SELECT task_id FROM issue_meta WHERE board_slug=?", (slug,))}
    for r in rows:
        if r["id"] not in known:
            ensure_issue_meta(slug, r["id"], r["title"])


def stage_native_ids(slug: str) -> set[str]:
    with wb_connect() as c:
        return {r["native_task_id"] for r in c.execute(
            "SELECT native_task_id FROM flow_attempts WHERE board_slug=?", (slug,))}


def create_business_card(slug: str, title: str, body: str, module: str, priority_label: str, connection=None) -> tuple[str, dict[str, Any]]:
    """创建工作台业务卡（待定只写工作台库，绝不创建原生 triage，避免自动拆解）。"""
    root_id = "wb_" + uuid.uuid4().hex[:12]
    now = int(time.time())
    with (contextlib.nullcontext(connection) if connection is not None else wb_connect()) as c:
        prefix = board_prefix(slug, slug)
        seq = c.execute("SELECT COALESCE(MAX(seq),0)+1 FROM issue_meta WHERE board_slug=?", (slug,)).fetchone()[0]
        issue_key = f"{prefix}-{seq}"
        c.execute(
            "INSERT INTO issue_meta(board_slug,task_id,seq,issue_key,module,priority_label,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (slug, root_id, seq, issue_key, module or "未分类", priority_label or "中", now),
        )
        c.execute(
            "INSERT INTO flow_cards(board_slug,root_task_id,title,body,module,priority_label,created_at,"
            "stage,stage_status,round,flow_version,updated_at) VALUES(?,?,?,?,?,?,?,'draft','draft',1,1,?)",
            (slug, root_id, title, body, module or "未分类", priority_label or "中", now, now),
        )
    meta = {"board_slug": slug, "task_id": root_id, "seq": seq, "issue_key": issue_key,
            "module": module or "未分类", "priority_label": priority_label or "中", "created_at": now}
    return root_id, meta


def serialize_business_card(slug: str, card: dict[str, Any], with_events: bool = False, batch=None) -> dict[str, Any]:
    """把工作台业务卡（含四阶段执行事实）序列化为看板卡片/详情结构。"""
    root_id = card["root_task_id"]
    if batch is not None and root_id in batch["meta"]:
        meta = batch["meta"][root_id]
        wd = batch["wd"]
        fi = dict(card, mode="flow", attempts=batch["attempts"][root_id],
                  events=batch["events"][root_id], issue_key=meta["issue_key"])
        fi["total_elapsed_seconds"] = sum(a["elapsed_seconds"] for a in fi["attempts"])
    else:
        meta = ensure_issue_meta(slug, root_id, card.get("title") or "")
        fi = flow_info(slug, root_id, include_checks=with_events)
        wd = project_workdir(slug)
    current_nid = fi.get("current_task_id") or ""
    native_status = "triage"
    result = ""
    runs: list[dict[str, Any]] = []
    atts: list[dict[str, Any]] = []
    native_events: list[dict[str, Any]] = []
    started_at = 0
    completed_at = 0
    if current_nid and not current_nid.startswith(DIRECT_EXEC_PREFIX):
        try:
            with kanban_connect(slug) as c:
                nr = c.execute("SELECT * FROM tasks WHERE id=?", (current_nid,)).fetchone()
                if nr:
                    native_status = nr["status"]
                    result = nr["result"] or ""
                    started_at = nr["started_at"] or 0
                    completed_at = nr["completed_at"] or 0
                    runs = [dict(x) for x in c.execute(
                        "SELECT id,status,profile,outcome,summary,error,started_at,ended_at,claim_lock,"
                        "claim_expires,worker_pid,last_heartbeat_at FROM task_runs WHERE task_id=? ORDER BY id",
                        (current_nid,))]
                    atts = [dict(x) for x in c.execute(
                        "SELECT id,filename,size,uploaded_by,created_at FROM task_attachments WHERE task_id=? ORDER BY id",
                        (current_nid,))]
                    if with_events:
                        native_events = [dict(x) for x in c.execute(
                            "SELECT id,run_id,kind,payload,created_at FROM task_events WHERE task_id=? ORDER BY id",
                            (current_nid,))]
        except Exception:
            pass
    if not result and fi["attempts"]:
        last = fi["attempts"][-1]
        result = fi.get("blocked_reason") or last.get("error") or last.get("summary") or ""
    column = ("parked" if fi["stage_status"] == "blocked"
              else fi["stage"] if fi["stage"] in STAGE_IDS or fi["stage"] in ("human", "done")
              else "triage")
    # 热路径不调用 Hermes CLI，仅从静态配置/当前执行记录取 Agent 名
    try:
        reg = batch["registry"] if batch else (json.loads(AGENTS_JSON.read_text(encoding="utf-8")) if AGENTS_JSON.is_file() else {})
        aid = (reg.get("stage_agents") or {}).get(fi["stage"], "")
        profile_name = fi.get("current_agent") or aid or "default"
    except Exception:
        profile_name = fi.get("current_agent") or "default"
    out = {
        "id": root_id, "issue_key": meta["issue_key"], "module": meta["module"],
        "priority_label": meta["priority_label"], "title": card.get("title") or "", "body": card.get("body") or "",
        "status": native_status, "status_label": STATUS_LABEL.get(native_status, native_status),
        "column": column, "assignee": profile_name, "priority": 0,
        "result": result, "idempotency_key": "", "model_override": "", "provider_override": "",
        "workspace_kind": "dir" if wd else "scratch", "workspace_path": wd,
        "created_at": card.get("created_at") or meta["created_at"], "started_at": started_at,
        "completed_at": completed_at, "last_failure_error": "", "block_kind": "", "consecutive_failures": 0,
        "runs": runs, "attachments": atts, "event_count": len(native_events),
        "parents": [], "run_count": len(runs), "flow": fi,
    }
    if with_events:
        with wb_connect() as w:
            out["comments"] = [dict(x) for x in w.execute(
                "SELECT id,author,body,created_at FROM local_comments WHERE board_slug=? AND task_id=? ORDER BY id",
                (slug, root_id))]
        out["events"] = native_events
        out["children"] = [a["native_task_id"] for a in fi.get("attempts", [])]
    return out


def enrich_attempts(task: dict[str, Any]) -> None:
    for a in task["flow"].get("attempts", []):
        nid = a["native_task_id"]
        try:
            slug = task["flow"]["board_slug"]
            if nid.startswith(DIRECT_EXEC_PREFIX):
                a["attachments"] = stage_artifacts(slug, nid)
                a["native_status"] = a["decision"] or task["flow"]["stage_status"]
                a["evidence"] = json.loads(a.get("checks") or "{}")
                continue
            with kanban_connect(slug) as c:
                a["attachments"] = [dict(x) for x in c.execute(
                    "SELECT id,filename,size,created_at FROM task_attachments WHERE task_id=? ORDER BY id", (nid,))]
                names = {x["filename"] for x in a["attachments"]}
                for d in declared_artifacts(slug, nid):
                    if d["filename"] not in names:
                        a["attachments"].append({"id": 0, "filename": d["filename"],
                                                 "size": d["size"], "created_at": 0})
                        names.add(d["filename"])
                nr = c.execute("SELECT status,result FROM tasks WHERE id=?", (nid,)).fetchone()
                a["native_status"] = nr["status"] if nr else "unknown"
                a["native_result"] = (nr["result"] or "") if nr else ""
        except Exception:
            a["attachments"] = []


def list_issues(slug: str) -> list[dict[str, Any]]:
    backfill_issue_meta(slug)
    hidden = stage_native_ids(slug)
    with wb_connect() as w:
        cards = [dict(r) for r in w.execute(
            "SELECT * FROM flow_cards WHERE board_slug=? AND root_task_id LIKE 'wb_%'", (slug,))]
        legacy_roots = {r["root_task_id"] for r in w.execute(
            "SELECT root_task_id FROM flow_cards WHERE board_slug=? AND root_task_id NOT LIKE 'wb_%'", (slug,))}
        batch = {"meta": {r["task_id"]: dict(r) for r in w.execute(
            "SELECT * FROM issue_meta WHERE board_slug=?", (slug,))},
            "attempts": defaultdict(list), "events": defaultdict(list), "wd": project_workdir(slug)}
        try:
            batch["registry"] = json.loads(AGENTS_JSON.read_text(encoding="utf8"))
        except (ValueError, OSError):
            batch["registry"] = {}
        now = int(time.time())
        for row in w.execute("SELECT root_task_id,native_task_id,stage,round,agent,model,decision,summary,"
                             "created_at,ended_at,error FROM flow_attempts WHERE board_slug=? ORDER BY id", (slug,)):
            item = dict(row)
            item["elapsed_seconds"] = max(0, (row["ended_at"] or now) - row["created_at"])
            batch["attempts"][row["root_task_id"]].append(item)
        for row in w.execute("SELECT * FROM flow_events WHERE board_slug=? ORDER BY id DESC LIMIT 60", (slug,)):
            batch["events"][row["root_task_id"]].append(dict(row))
    out = [serialize_business_card(slug, card, batch=batch) for card in cards]
    with kanban_connect(slug) as c:
        rows = c.execute("SELECT * FROM tasks ORDER BY created_at DESC").fetchall()
        # 存量原生任务（无工作台业务卡）保留；阶段执行任务不占卡位
        out += [serialize_task(slug, r, c) for r in rows
                if r["id"] not in hidden and r["id"] not in legacy_roots
                and r["status"] != "archived"]
    out.sort(key=lambda x: x.get("created_at") or 0, reverse=True)
    return out


def get_issue_detail(slug: str, task_id: str) -> dict[str, Any]:
    with wb_connect() as w:
        card = w.execute("SELECT * FROM flow_cards WHERE board_slug=? AND root_task_id=?",
                         (slug, task_id)).fetchone()
    if card and task_id.startswith("wb_"):
        task = serialize_business_card(slug, dict(card), with_events=True)
        enrich_attempts(task)
        return task
    with kanban_connect(slug) as c:
        row = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            raise FileNotFoundError("任务不存在")
        task = serialize_task(slug, row, c)
        task["events"] = [dict(x) for x in c.execute(
            "SELECT id,run_id,kind,payload,created_at FROM task_events WHERE task_id=? ORDER BY id",
            (task_id,)
        )]
        task["comments"] = [dict(x) for x in c.execute(
            "SELECT id,author,body,created_at FROM task_comments WHERE task_id=? ORDER BY id",
            (task_id,)
        )]
        task["children"] = [x["child_id"] for x in c.execute(
            "SELECT child_id FROM task_links WHERE parent_id=?", (task_id,)
        )]
    enrich_attempts(task)
    return task


def read_attachment(slug: str, task_id: str, filename: str) -> tuple[bytes, str]:
    if task_id.startswith(DIRECT_EXEC_PREFIX):
        for a in stage_artifacts(slug, task_id):
            if filename == a["filename"]:
                return Path(a["path"]).read_bytes(), (mimetypes.guess_type(filename)[0] if filename.endswith((".png",".jpg")) else "text/plain; charset=utf-8")
        raise FileNotFoundError("本轮附件不存在")
    if not TASK_ID_RE.fullmatch(task_id) or not FILENAME_RE.fullmatch(filename):
        raise ValueError("非法附件路径")
    base = (board_dir(slug) / "attachments" / task_id).resolve()
    target = (base / filename).resolve()
    if base not in target.parents or not target.is_file():
        # Agent 用绝对路径声明 artifacts 时 Hermes 不转存附件，但文件仍在项目文件夹里
        for a in declared_artifacts(slug, task_id):
            if a["filename"] == filename:
                f = Path(a["path"])
                return f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        raise FileNotFoundError("附件不存在或越权")
    return target.read_bytes(), mimetypes.guess_type(target.name)[0] or "application/octet-stream"


# ---------------------------------------------------------------------------
# Hermes CLI 调用
# ---------------------------------------------------------------------------
def hermes_env() -> dict[str, str]:
    env = os.environ.copy()
    winapps = str(Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps")
    env["PATH"] = winapps + os.pathsep + env.get("PATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    env["HERMES_HOME"] = str(HERMES_HOME)
    # 剥离宿主沙箱注入的 Python/Node 启动钩子：它们会在 Hermes CLI 退出时反复等待
    # safe-delete 状态锁（每次 7-8 秒、无限重试），导致 profile list/skills list 卡死超时。
    for k in ("PYTHONPATH", "NODE_OPTIONS"):
        env.pop(k, None)
    for k in list(env):
        if k.startswith("CODEBUDDY_SAFE_DELETE"):
            env.pop(k, None)
    return env


def run_hermes(args: list[str], timeout: int = 120) -> tuple[int, str]:
    if not HERMES_EXE:
        return 127, "hermes 可执行文件未找到"
    try:
        p = subprocess.run(
            [HERMES_EXE] + args, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, env=hermes_env(),
        )
        out = (p.stdout or "") + (("\n" + p.stderr) if p.stderr else "")
        return p.returncode, out.strip()
    except subprocess.TimeoutExpired:
        return 124, "命令超时"
    except Exception as e:
        return 1, f"{type(e).__name__}: {e}"


def parse_task_id(out: str) -> str:
    m = re.search(r'"(?:id|task_id)"\s*:\s*"([a-zA-Z0-9_-]+)"', out)
    if m:
        return m.group(1)
    m = re.search(r"\b(t_[a-f0-9]{8,})\b", out)
    return m.group(1) if m else ""


def maybe_dispatch(slug: str, max_tasks: int = 4, kind: str = "dispatch") -> None:
    """Gateway 在线时由内嵌派发器统一 spawn；仅离线时回退到 CLI 派发，避免争抢 claim。"""
    if gateway_status()["webapp_ok"]:
        return
    async_dispatch(slug, max_tasks, kind)


def async_dispatch(slug: str, max_tasks: int = 4, kind: str = "dispatch") -> None:
    def worker():
        with wb_connect() as c:
            need_hermes = c.execute(
                "SELECT 1 FROM flow_cards WHERE board_slug=? AND stage_status IN ('queued','running') "
                "AND graph='' AND paused=0 AND current_task_id NOT LIKE ? LIMIT 1",
                (slug, DIRECT_EXEC_PREFIX + "%")).fetchone()
        if not need_hermes:
            # 全链路直连执行，无需 Hermes dispatcher 介入
            return
        code, output = run_hermes(
            ["kanban", "--board", slug, "dispatch", "--max", str(max_tasks)], timeout=600
        )
        output=ops.clean(output)
        LAST_DISPATCH[slug] = time.time()
        with wb_connect() as c:
            c.execute(
                "INSERT INTO dispatch_log(board_slug,kind,output,exit_code,created_at) VALUES(?,?,?,?,?)",
                (slug, kind, output, code, int(time.time())),
            )
        with DISPATCH_LOCK:
            DISPATCH_HISTORY.insert(0, {
                "board_slug": slug, "kind": kind, "output": output,
                "exit_code": code, "created_at": int(time.time()),
            })
            del DISPATCH_HISTORY[20:]
    threading.Thread(target=worker, daemon=True).start()


def gateway_status() -> dict[str, Any]:
    pid = 0
    try:
        pid_file = HERMES_HOME / "gateway.pid"
        if pid_file.is_file():
            raw = pid_file.read_text(encoding="utf-8").strip()
            try:
                pid = int(json.loads(raw).get("pid") or 0)
            except Exception:
                pid = int(raw)
    except Exception:
        pid = 0
    api_ok = False
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:9120/api/status", timeout=2) as r:
            api_ok = r.status == 200
    except Exception:
        pass
    return {"pid": pid, "webapp_ok": api_ok, "webapp_url": "http://127.0.0.1:9120"}


def profiles() -> list[str]:
    return [a["name"] for a in list_agents()] or ["default"]


# ---------------------------------------------------------------------------
# 四环节流程推进引擎（随本地服务常驻，关闭浏览器仍继续）
# ---------------------------------------------------------------------------
def declared_artifacts(slug: str, native_task_id: str) -> list[dict[str, Any]]:
    """兜底读取 kanban_complete 事件里声明的交付物。

    若 Agent 把 artifacts 写成绝对路径，Hermes 不会转存到 task_attachments，
    但文件确实写在项目文件夹里。这里从 completed 事件解析路径并做目录越界校验，
    保证后续阶段照样能拿到上游产物。
    """
    wd = project_workdir(slug)
    if not wd:
        return []
    root = Path(wd).resolve()
    with kanban_connect(slug) as c:
        rows = c.execute(
            "SELECT payload FROM task_events WHERE task_id=? AND kind='completed' ORDER BY id",
            (native_task_id,)).fetchall()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in rows:
        try:
            payload = json.loads(r["payload"] or "{}")
        except Exception:
            continue
        arts = payload.get("artifacts") or []
        if isinstance(arts, str):
            arts = [arts]
        if not isinstance(arts, list):
            continue
        for raw in arts:
            s = str(raw).strip()
            if not s:
                continue
            p = Path(s)
            cand = p if p.is_absolute() else root / p
            try:
                resolved = cand.resolve()
                resolved.relative_to(root)
            except Exception:
                continue
            if not resolved.is_file() or resolved.name in seen:
                continue
            seen.add(resolved.name)
            out.append({"filename": resolved.name, "path": str(resolved),
                        "size": resolved.stat().st_size, "source": "declared"})
    return out


def stage_artifacts(slug: str, native_task_id: str) -> list[dict[str, Any]]:
    """某次阶段运行的全部可用交付物：直连执行读归档目录，历史任务读 Hermes 附件 + 事件声明。"""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    if str(native_task_id).startswith(DIRECT_EXEC_PREFIX):
        with wb_connect() as c:
            r = c.execute("SELECT root_task_id,module,archive,stage FROM flow_attempts WHERE board_slug=? AND native_task_id=?",
                          (slug, native_task_id)).fetchone()
        if r:
            if r["archive"]:
                folder = Path(r["archive"])
            else:
                key = ensure_issue_meta(slug, r["root_task_id"], "")["issue_key"]
                folder = stage_project_dir(slug, r["module"] or "未分类", key)
            if folder.is_dir():
                definitions=frozen(slug,r["root_task_id"]) if r["stage"] in STAGE_IDS else {}
                for f in sorted(folder.iterdir()):
                    if (f.is_file() and not f.is_symlink() and
                            (f.name == definitions.get(r["stage"],{}).get("filename","result.md") or (r["archive"] and f.name in ("changes.patch","result.md") or re.fullmatch(r"proof-[a-zA-Z0-9_-]+\.(?:png|jpg|log)",f.name)) or
                             (r["archive"] and re.fullmatch(r"check-\d+\.log", f.name)))):
                        out.append({"filename": f.name, "path": str(f),
                                    "size": f.stat().st_size, "source": "local"})
        return out
    base = board_dir(slug) / "attachments" / native_task_id
    if base.is_dir():
        for f in sorted(base.iterdir()):
            if f.is_file():
                out.append({"filename": f.name, "path": str(f),
                            "size": f.stat().st_size, "source": "native"})
                seen.add(f.name)
    for d in declared_artifacts(slug, native_task_id):
        if d["filename"] not in seen:
            seen.add(d["filename"])
            out.append(d)
    return out


def upstream_artifacts(slug: str, root_id: str, before_stage: str) -> list[dict[str, str]]:
    """每个上游阶段只交接最近通过且未过期的主文件。"""
    order = STAGE_IDS
    idx = order.index(before_stage) if before_stage in order else -1
    out = []
    with wb_connect() as c:
        rows = c.execute(
            "SELECT * FROM flow_attempts WHERE board_slug=? AND root_task_id=? ORDER BY id",
            (slug, root_id)).fetchall()
    definitions=frozen(slug,root_id)
    latest = {r["stage"]: r for r in rows if r["decision"] == "pass"}
    for sid in order[:idx] if idx >= 0 else order:
        if sid not in latest:
            continue
        for a in stage_artifacts(slug, latest[sid]["native_task_id"]):
            if a["filename"] == definitions[sid]["filename"]:
                out.append({"stage": sid, "filename": a["filename"], "path": a["path"], "size": a["size"]})
    return out


EXCERPT_HEADINGS = ("验收标准", "测试用例", "验收判定", "目标与范围", "范围", "阻塞判定", "验收口径")
EXCERPT_MAX_CHARS = 8000


def make_plan_excerpt(slug: str, root_id: str, stage_id: str, round_no: int,
                      up: list[dict[str, str]]) -> dict[str, str] | None:
    """从 plan.md 切出与验收/范围相关的章节，避免把几十 KB 全文喂给评审/验收模型。"""
    plan = next((u for u in up if u.get("stage") == "plan"), None)
    if not plan:
        return None
    src = Path(plan["path"])
    if not src.is_file():
        return None
    try:
        text = src.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if len(text) <= EXCERPT_MAX_CHARS:
        return None
    blocks = re.split(r"(?=^#{1,3}\s)", text, flags=re.M)
    picked = [b for b in blocks if re.match(r"^#{1,3}\s", b)
              and any(k in b.splitlines()[0] for k in EXCERPT_HEADINGS)]
    excerpt = "\n".join(picked).strip() if picked else text[:EXCERPT_MAX_CHARS]
    excerpt = excerpt[:EXCERPT_MAX_CHARS]
    header = (f"> 本文件为 `plan.md` 的验收相关摘录（原文 {len(text)} 字符，"
              f"摘录 {len(excerpt)} 字符）。完整方案见：{src}\n"
              "> 只需在摘录不足以判定时再按需读取原文对应章节，不要全文重读。\n\n")
    out = TMP_DIR / f"aiteam-excerpt-{slug}-{root_id}-{stage_id}-r{round_no}.md"
    out.write_text(header + excerpt, encoding="utf-8")
    return {"stage": "plan 摘录", "filename": "plan-excerpt.md", "path": str(out),
            "size": out.stat().st_size}


def prompt_upstream(slug: str, root_id: str, stage_id: str, round_no: int,
                    up: list[dict[str, str]]) -> list[dict[str, str]]:
    """③/④ 只拿最小必要清单；不重复列历史轮次、不把上轮长报告当必读。"""
    if stage_id not in ("review", "verify"):
        return up
    definitions=frozen(slug,root_id)
    allow = {definitions[sid]["filename"] for sid in STAGE_IDS[:STAGE_IDS.index(stage_id)]}
    chosen: list[dict[str, str]] = []
    seen: set[str] = set()
    for u in up:
        fn = u.get("filename") or ""
        if fn not in allow:
            continue
        key = os.path.normcase(os.path.abspath(u["path"]))
        if key in seen:
            continue
        seen.add(key)
        chosen.append(u)
    excerpt = make_plan_excerpt(slug, root_id, stage_id, round_no, chosen)
    if excerpt:
        chosen = [u for u in chosen if u.get("stage") != "plan"]
        chosen.insert(0, excerpt)
    return chosen


def review_human_items(up: list[dict[str, str]]) -> str:
    """从 ③ 的 review.md 抽取「待人工确认」小节，随 ④ 任务单移交人工。"""
    report = next((u for u in up if u.get("stage") == "review"), None)
    if not report or not Path(report["path"]).is_file():
        return ""
    try:
        lines = Path(report["path"]).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    start = -1
    for i, line in enumerate(lines):
        if re.match(r"^#{1,4}\s", line) and ("待人工确认" in line or "需人工确认" in line):
            start = i
            break
    if start >= 0:
        picked = []
        for line in lines[start:start + 14]:
            if picked and re.match(r"^#{1,4}\s", line):
                break
            if line.strip():
                picked.append(line)
        if picked:
            return "\n".join(picked[:12])
    # 报告也可能用表格行（| 待人工确认 | AH-01 | ... |）记录，同样提取移交
    rows = [ln.strip() for ln in lines
            if ("待人工确认" in ln or "需人工确认" in ln)
            and (ln.strip().startswith("|") or ln.strip().startswith("-"))]
    return "\n".join(rows[:8])


def stage_report_verdict(stage_id: str, atts: list[dict[str, Any]],
                         started_at: int = 0, filename="") -> dict[str, Any]:
    """读本阶段主交付物并判定结论；非 ③/④ 或无有效新报告时返回 unknown（保持原行为）。"""
    if stage_id not in ("review", "verify"):
        return {"verdict": "unknown", "evidence": [], "report": "", "mtime": 0}
    fname = filename or STAGE_BY_ID[stage_id]["filename"]
    hit = next((a for a in atts if a["filename"] == fname), None)
    if not hit:
        return {"verdict": "unknown", "evidence": [], "report": fname, "mtime": 0,
                "reason": "未找到本阶段主交付物，跳过结论判定"}
    p = Path(hit["path"])
    try:
        mtime = int(p.stat().st_mtime)
        if started_at and mtime < started_at - 120:
            return {"verdict": "unknown", "evidence": [], "report": fname, "mtime": mtime,
                    "reason": "报告未在本轮更新（疑似旧产物），跳过结论判定"}
        v = verdict_from_report(p.read_text(encoding="utf-8", errors="replace")[:200000])
    except OSError as e:
        return {"verdict": "unknown", "evidence": [], "report": fname, "mtime": 0,
                "reason": f"报告不可读: {type(e).__name__}: {e}"[:200]}
    v.update({"report": fname, "mtime": mtime, "path": str(p)})
    return v


def auto_return_on_verdict(slug: str, card: dict[str, Any], stage_id: str,
                           verdict: dict[str, Any]) -> bool:
    """报告结论不通过时按流程策略自动退回上游；失败/不适合自动处理时交还人工。"""
    root_id = card["root_task_id"]
    stage_name = STAGE_BY_ID[stage_id]["name"]
    policy = load_flow_policy()
    if not policy.get("auto_return_on_reject", True):
        verdict["guard_reason"] = "流程策略已关闭自动退回"
        flow_event(slug, root_id, stage_id, "verdict_rejected",
                   "报告结论不通过；流程策略已关闭自动退回，等待人工处理")
        return False
    to_stage = str(policy.get("auto_return_stage") or "impl").strip()
    if to_stage not in STAGE_IDS or STAGE_IDS.index(to_stage) >= STAGE_IDS.index(stage_id):
        verdict["guard_reason"] = f"自动退回目标 {to_stage} 不合法（须早于 {stage_id}）"
        flow_event(slug, root_id, stage_id, "verdict_rejected",
                   f"自动退回目标 {to_stage} 不合法（须早于 {stage_id}），等待人工处理")
        return False
    # 自动退回上限与「无进展」止损：避免同一张卡在 ②↔③ 之间来回空转
    limit = int(policy.get("max_auto_returns", 2) or 0)
    with wb_connect() as c:
        rows = c.execute("SELECT created_at, detail FROM flow_events WHERE board_slug=? "
                         "AND root_task_id=? AND kind='auto_returned' ORDER BY id DESC LIMIT 50",
                         (slug, root_id)).fetchall()
    last = rows[0] if rows else None
    if last and int(verdict.get("mtime") or 0) < int(last["created_at"]):
        verdict["guard_reason"] = "报告结论仍不通过且未更新，已避免重复自动退回"
        flow_event(slug, root_id, stage_id, "verdict_rejected",
                   "报告结论仍不通过且未更新，已避免重复自动退回，等待人工处理")
        return False
    if limit > 0 and len(rows) >= limit:
        verdict["guard_reason"] = f"自动退回已达上限（{limit} 次），转人工处理"
        flow_event(slug, root_id, stage_id, "verdict_rejected",
                   f"报告结论不通过，但本卡自动退回已达上限（{limit} 次），转人工处理")
        return False
    # A count is not a failure identity. Never send an unrelated file back for edits.
    with wb_connect() as c:
        attempts=c.execute("""SELECT checks FROM flow_attempts WHERE board_slug=? AND root_task_id=?
                            AND decision='rejected' AND stage=? ORDER BY id DESC LIMIT 2""",
                           (slug,root_id,stage_id)).fetchall()
    failures=[[r for r in json.loads(a[0] or "{}").get("rows",[]) if r["status"]=="fail"] for a in attempts]
    if failures and failures[0]:
        current=failures[0]
        names="、".join(r["name"] for r in current)
        reason=""
        if len(failures)>1 and failures[1] and {r["name"] for r in current}!={r["name"] for r in failures[1]}:
            reason="失败检查已变化（上轮 "+ "、".join(r["name"] for r in failures[1])+"，本轮 "+names+"）"
        if any(r["name"]=="Git 差异格式" for r in current) and not card.get("checkout"):
            reason+=( "。" if reason else "")+"原地工作区格式检查失败，可能包含同期其他改动"
        if reason:
            verdict["guard_reason"]=reason+"，请核对检查日志和文件归属"
            flow_event(slug,root_id,stage_id,"verdict_rejected",verdict["guard_reason"])
            return False
    cur_block = verdict.get("blocking")
    if rows and isinstance(cur_block, int) and cur_block > 0:
        prev = re.search(r"阻塞项=(\d+)", rows[0]["detail"] or "")
        if prev and cur_block >= int(prev.group(1)):
            verdict["guard_reason"] = (f"本轮阻塞项（{cur_block}）未少于上轮（{prev.group(1)}），"
                                       "疑似无进展或范围扩张，转人工处理")
            flow_event(slug, root_id, stage_id, "verdict_rejected",
                       f"报告结论不通过：本轮阻塞项 {cur_block} 条，未少于上轮 {prev.group(1)} 条，"
                       "疑似无进展或范围扩张，转人工处理")
            return False
    new_round = int(card["round"]) + 1
    try:
        round_guard(card, new_round)
    except ValueError as e:
        mark_blocked(slug, root_id, stage_id,
                     f"「{stage_name}」报告结论不通过，但{e}；请人工确认后退回重做")
        return False
    evidence = "；".join(verdict.get("evidence") or [])[:600]
    reason = (f"由「{stage_name}」报告结论不通过自动退回「{STAGE_BY_ID[to_stage]['name']}」"
              f"（第 {new_round} 轮）：请按报告清单修复后重走后续环节。\n"
              f"判定依据（{verdict.get('report') or '本阶段交付物'}）：{evidence}")
    try:
        nid = create_stage_task(slug, dict(card), to_stage, new_round, extra=reason)
    except Exception as e:
        with wb_connect() as c:
            latest,_=dag.load(c,slug,root_id)
            if (latest["revision"]!=card["revision"] or c.execute(
                    "SELECT 1 FROM native_pending WHERE slug=? AND rid=?",(slug,root_id)).fetchone()):
                flow_event(slug,root_id,stage_id,"handoff_error",ops.clean(e))
                return True
        flow_event(slug, root_id, stage_id, "verdict_rejected",
                   f"自动退回派发失败，等待人工处理: {type(e).__name__}: {e}"[:400])
        mark_blocked(slug, root_id, stage_id,
                     f"「{stage_name}」报告结论不通过，自动退回派发失败: {type(e).__name__}: {e}")
        return False
    block_txt = f"阻塞项={cur_block}" if isinstance(cur_block, int) else "阻塞项=未标注"
    flow_event(slug, root_id, stage_id, "stage_rejected",
               f"结论不通过（{verdict.get('report')}，{block_txt}）: {evidence[:280]}")
    flow_event(slug, root_id, to_stage, "auto_returned",
               f"按「{stage_name}」报告结论自动退回（第 {new_round} 轮，{block_txt}）: {evidence[:260]}")
    if not nid.startswith(DIRECT_EXEC_PREFIX): maybe_dispatch(slug, 2, "flow-verdict-return")
    return True


AI_TEAM_ROLE_BY_STAGE = {"plan": "docs", "impl": "code", "review": "review", "verify": "workbuddy"}


def build_ai_team_stage_prompt(slug: str, root_id: str, stage_id: str, stage: dict[str, Any],
                               agent: dict[str, Any], card_title: str, card_body: str,
                               meta: dict[str, Any], wd: str, up: list[dict[str, str]],
                               idx: int, round_no: int, extra: str,
                               model_override: str = "", module: str = "",
                               light_verify: bool = False, light_state=None) -> tuple[str, str, str]:
    """生成独立任务单，由本机 ai-team 成员直连执行本阶段。

    model_override 为空时用成员模型方案里的主用模型；非空表示人工显式切换，
    会写进任务单与 runner 命令，由工作台在 CLI 侧指定模型。
    """
    runtime = agent.get("runtime") or {}
    role = str(runtime.get("role") or bound_role_for_stage(stage_id, slug))
    options = role_model_options(role)
    model = (model_override or "").strip() or options[0]
    switched = bool(model_override) and model != options[0]
    definitions=frozen(slug,root_id)
    fname = stage["filename"]
    module = safe_dirname(module or meta.get("module") or "未分类")
    project_name = board_display_name(slug)
    project_dir = stage_project_dir(slug, module, meta["issue_key"])
    project_dir.mkdir(parents=True, exist_ok=True)
    out_file = project_dir / fname
    brief_file = TMP_DIR / f"aiteam-brief-{slug}-{root_id}-{stage_id}-r{round_no}.md"
    if stage_id=="verify" and light_verify:
        with wb_connect() as c:
            row=c.execute("SELECT checks FROM flow_attempts WHERE board_slug=? AND root_task_id=? AND stage='review' AND decision='pass' ORDER BY id DESC LIMIT 1",(slug,root_id)).fetchone()
            review=json.loads(row[0] or "{}") if row else {"manual":True}
            frozen_spec=assurance.read(c,slug,"spec",root_id)
            contract=quality.get(c,slug,root_id)
        brief,flags=acceptance.build(card_title+"\n"+card_body,up,review_human_items(up),scope_block(slug),extra,frozen_spec,contract,review)
        if light_state is not None:
            light_state.update(flags,plain=not (contract or frozen_spec or extra or card_body.strip() or round_no>1))
        brief_file.write_text(brief,encoding="utf8")
        return brief,brief_file,out_file
    ctx = project_context_block(slug, module, root_id, meta["issue_key"])
    up = prompt_upstream(slug, root_id, stage_id, round_no, up)
    if stage_id in ("review", "verify"):
        human_items = review_human_items(up)
        ctx = ctx.split("## 同分组既有记录")[0]
        snippets = []
        for item in up:
            fn = item["filename"]
            text = Path(item["path"]).read_text(encoding="utf8", errors="replace")
            if fn in (definitions["plan"]["filename"], "plan-excerpt.md"):
                ac = [line[:220] for line in text.splitlines() if re.search(r"AC[-_ ]?\d+|验收标准|主流程", line, re.I)]
                text = "\n".join(ac) or text
            elif fn == definitions["impl"]["filename"] and stage_id == "verify":
                continue
            elif fn == definitions["review"]["filename"]:
                continue
            snippets.append(fn + "\n" + text[:(1400 if stage_id == "review" else 2600)])
        up = []
    model_label = (f"{model}（轻量验收模式，工作台指定）" if (stage_id == "verify" and light_verify)
                   else f"{model}{'（人工显式切换，原主用模型 ' + options[0] + '）' if switched else ''}")
    brief = f"""# 【{project_name}｜{module}｜{meta['issue_key']}】{stage['name']} · 任务单（第 {round_no} 轮）

{ctx}

## 原始需求（用户原话）
{card_title}
{card_body}

## 本会话归档目录
{project_dir}
所有交付文件写入此目录，产物文件名：{fname}

## 本次指定模型
{model_label}
本阶段由工作台通过 CLI 指定上述模型执行。你只需专注完成本阶段职责并写出交付物；无需自行核对模型名称、授权状态或切换模型。若模型调用失败，由工作台统一处理。

## 本阶段职责
{agent.get('role') or stage['role']}

## 本阶段必须交付
{stage['deliverable']}

## 上游已通过的交付物（请先读取）
""" + ("\n".join(f"- [{u['stage']}] {u['filename']} -> {u['path']}" for u in up)
        if up else "（无上游产物，本阶段为首环节）")
    if stage_id == "impl":
        brief += "\n仅定点检索涉及的接口和文件，限制命令输出。相同检查无新证据时停止重复，报告阻塞和复测条件。"
        if round_no > 1:
            brief = brief.replace("上游已通过的交付物（请先读取）", "上游资料（按需定位相关章节）")
            brief += "\n本轮局部返工，先看退回意见，核对当前差异。保留已通过项，不重复全仓扫描或全文读取历史报告。"
            for item in up:
                if item.get("stage") == "plan":
                    with Path(item["path"]).open(encoding="utf8", errors="replace") as plan:
                        lines = plan.read(32768).splitlines()
                    brief += "\n计划摘录（不完整，缺项请查原文）：\n" + "\n".join(
                        line[:220] for line in lines if re.search(r"AC[-_ ]?\d+|验收标准|约束|禁止", line, re.I)
                    )[:2200]
                    break
        brief += "\n实施说明开头列出变更文件、自测命令与结果。请勿提交 Git 或改动已有归档。"
    if stage_id == "plan":
        brief += "\n开头列出本卡核心验收清单，每行 AC01 等编号、操作与可观察结果，最多 10 条。"
    if stage_id in ("review", "verify"):
        brief = brief.split("## 本阶段职责")[0] + (
            "## 本阶段职责\n" + stage["role"] + "\n" + stage["deliverable"] +
            "\n仅返回报告正文，由平台写入。不要再次读取上游文档、扫描工程或重复执行测试。"
            "\n## 本卡摘要\n" + "\n".join(snippets))
        brief += ("\n\n## 结论行（工作台会读取并据此自动退回；仅阻塞项会触发退回）\n"
                  "报告开头或结尾必须写一行明确结论，且只写一种：\n"
                  "- 通过：`## 结论：PASS` 或 `| **验收结论** | **通过（PASS）** |`\n"
                  "- 不通过：`## 结论：needs_changes` 或 "
                  "`| **验收结论** | **不通过（FAIL），退回实施阶段修复** |`\n"
                  "工作台只读取含「结论 / 综合验收 / 验收判定 / 最终处理建议」等标识的短行；"
                  "正文的问题清单、测试用例、「余额不足」等描述不会被当成结论。\n"
                  "\n## 评审/验收口径（按此分级，避免无谓返工）\n"
                  "- **只判本卡目标范围内**的功能与验收项；不要把 `plan.md` 全文所有 AC/TC 都要求本轮闭环，"
                  "范围外问题归入「建议/范围外」，不阻塞放行。\n"
                  "- 问题分级：只有 **P0/P1 且「实施侧本轮能自行修改」** 的才算**阻塞项**；"
                  "需求范围确认、策划拍板、人工实机验证、货币优先级、线上配置等待人工决定的事项归"
                  "「待人工确认」，**不得计为阻塞项**；P2/文档/优化/纯建议归「建议/范围外」。\n"
                  "- 结论行下方**必须固定写三行汇总**（工作台按数字判断是否退回，缺失时暂停核对）：\n"
                  "  - 阻塞项（P0/P1 且实施可修）: <数字>\n"
                  "  - 待人工确认: <数字>\n"
                  "  - 建议/范围外: <数字>\n"
                  "- 若结论为 `needs_changes` 但**阻塞项为 0**，工作台判为「附条件通过」继续推进，"
                  "待人工确认项随报告交人工验收；仅当阻塞项 > 0 才会自动退回上游。")
    if stage_id == "review":
        brief += ("\n\n## 轻量评审（控制 token 与输出）\n"
                  "- 仅在差异摘录不足时定点查看相关函数；未验证风险写入待人工确认。\n"
                  "- 阻塞项最多列 5 条、待人工确认最多列 5 条、建议/范围外最多列 3 条，"
                  "每条一行并写明证据文件；不要复制 `plan.md` 原文或完整测试用例表。")
    elif stage_id == "verify":
        brief += ("\n\n## 功能验收（控制 token 与输出）\n"
                  "- 逐项核对本卡验收标准，未实测项必须写入待人工确认，"
                  "不要扫描项目目录，不要重读上轮 `verify-report.md` 全文。\n"
                  "- 报告不超过 10 行：结论行 + 三行汇总 + 主流程实测证据和未通过项（每条一行，"
                  "写明证据文件或行号）；禁止复述验收标准、测试用例表与上游报告原文。")
        if human_items:
            brief += ("\n\n## ③ 移交人工确认（随验收报告交人工，不得计为阻塞项）\n" + human_items)
    if extra:
        brief += "\n\n## 退回意见 / 特别说明\n" + extra
    if project_scope(slug)["scope"] == "client":
        brief += ("\n仅实施客户端。涉及服务端时，单列「服务端交接报告」，包括现象、接口与错误码、配置依赖、"
                  "已验证边界、服务端待办及复测条件。禁止修改服务端。外部阻塞列入待人工，不得宣称联调已通过。")
    brief_file.write_text(brief, encoding="utf-8")
    return brief, brief_file, out_file


def runner_command(role: str, anchor: str, brief_file: Path, out_file: Path,
                   cfg: dict[str, Any], model: str) -> str:
    """拼接 Stagora 直连成员 CLI 的命令（不经过 Hermes 协调者）。"""
    sandbox = cfg.get("docs_sandbox", "read-only")
    timeout = int(cfg.get("timeout") or 1800)
    return (f'python "{AI_TEAM_RUNNER}" --role {role} --project "{anchor}" '
            f'--brief "{brief_file}" --out "{out_file}" --sandbox {sandbox} --timeout {timeout} '
            f'--model "{model}"')


def project_checks(slug):
    with wb_connect() as c:
        row = c.execute("SELECT settings FROM project_checks WHERE slug=?", (slug,)).fetchone()
    cfg = json.loads(row[0]) if row else {"git": (Path(project_workdir(slug)) / ".git").exists(),
                                        "timeout": 300, "strict": False}
    rules = validation.catalog(DATA_DIR, slug)
    return {"isolate": False, **cfg, "rules": [{"name": r["name"], "stage": r["stage"],
                             "paths": r.get("paths", [])} for r in rules]}


SUBMITTED = set()


def execution_args(spec):
    out = Path(spec["out"])
    if spec["checkout"]:
        out = Path(spec["checkout"]) / ".stagora-reports" / out.parent.name / out.name
    return [sys.executable, str(AI_TEAM_RUNNER), "--role", spec["role"], "--project", spec["anchor"],
            "--brief", spec["brief"], "--out", str(out), "--sandbox", spec["sandbox"],
            "--timeout", str(spec["timeout"]), "--model", spec["model"]] + (["--implement"] if spec.get("implement") else [])


def enqueue_stage(slug, root_id, stage, number, nid, spec):
    if nid in SUBMITTED:
        return
    SUBMITTED.add(nid)
    try:
        stage_executor(stage).submit(run_attempt, slug, root_id, stage, number, nid, spec)
    except Exception as exc:
        SUBMITTED.discard(nid)
        if active_attempt(slug,root_id,nid):
            mark_blocked(slug,root_id,stage,"执行器提交失败："+ops.clean(exc))
        raise


def run_attempt(slug, root_id, stage, number, nid, spec):
    try:
        _execute_local_stage(slug, root_id, stage, number, nid, execution_args(spec), Path(spec["out"]),
                             spec["model"], spec["anchor"], spec["timeout"], Path(spec["brief"]), spec)
    except Exception as exc:
        with FLOW_LOCK:
            if active_attempt(slug, root_id, nid):
                mark_blocked(slug, root_id, stage, str(exc)[:600])
    finally:
        with FLOW_LOCK:
            SUBMITTED.discard(nid)
            jobs.finish(nid)


def recover_interrupted():
    with FLOW_LOCK, wb_connect() as c:
        c.execute("UPDATE flow_attempts SET decision='interrupted',error='辅助调用中断，须人工核对',ended_at=? WHERE stage IN ('diagnosis','preflight') AND ended_at IS NULL",(int(time.time()),))
        cards = c.execute("SELECT f.*,a.dispatch,a.decision FROM flow_cards f LEFT JOIN flow_attempts a ON "
                          "a.board_slug=f.board_slug AND a.native_task_id=f.current_task_id "
                          "WHERE f.current_task_id LIKE 'local:%' AND f.stage_status IN ('queued','running')").fetchall()
        for row in cards:
            slug, root_id, nid = row["board_slug"], row["root_task_id"], row["current_task_id"]
            if nid in SUBMITTED:
                continue
            if row["stage_status"] == "queued" and row["dispatch"] and not row["decision"]:
                try:
                    spec = json.loads(row["dispatch"])
                    if (Path(spec["brief"]).is_file() and Path(spec["out"]).parent.is_dir()
                            and spec["checkout"] == row["checkout"]
                            and (not spec["source"] or Path(project_workdir(slug)).resolve() == Path(spec["source"]))):
                        if not row["paused"]:
                            enqueue_stage(slug, root_id, row["stage"], row["round"], nid, spec)
                        continue
                except (ValueError, KeyError, OSError):
                    pass
            reason = "执行中断或派发材料不可用。请核对工作目录后再重试。"
            now = int(time.time())
            c.execute("UPDATE flow_cards SET stage_status='waiting_input',blocked_reason=?,"
                      "waiting_question=?,updated_at=? WHERE board_slug=? AND root_task_id=?",
                      (reason, reason, now, slug, root_id))
            c.execute("UPDATE flow_attempts SET decision='interrupted',error=?,ended_at=? "
                      "WHERE board_slug=? AND native_task_id=?", (reason, now, slug, nid))


def cancel_stage(slug, card, reason="人工取消"):
    nid = card["current_task_id"] or ""
    if not nid.startswith(DIRECT_EXEC_PREFIX) or card["stage_status"] not in ("running", "queued"):
        raise ValueError("只能取消正在排队或执行的本机任务")
    with wb_connect() as c:
        current,_=dag.load(c,slug,card["root_task_id"])
        if current["revision"]!=card["revision"] or current["current_task_id"]!=nid:
            raise ValueError("执行已更新")
    if nid in SUBMITTED:
        jobs.stop(nid)
    now = int(time.time())
    with wb_connect() as c:
        changed = c.execute("UPDATE flow_cards SET stage_status='blocked',paused=0,blocked_reason=?,"
                            "waiting_question='',updated_at=? WHERE board_slug=? AND current_task_id=? "
                            "AND stage_status IN ('queued','running') AND revision=?", (reason, now, slug, nid,card["revision"]))
        if not changed.rowcount:
            raise ValueError("任务状态已更新，请刷新")
        c.execute("UPDATE flow_attempts SET decision='cancelled',error=?,ended_at=? "
                  "WHERE board_slug=? AND native_task_id=?", (reason, now, slug, nid))
    flow_event(slug, card["root_task_id"], card["stage"], "cancelled", reason)


def implementation_archive(slug, root_id):
    with wb_connect() as c:
        row = c.execute("SELECT archive FROM flow_attempts WHERE board_slug=? AND root_task_id=? "
                        "AND stage IN ('impl','node:_join') AND decision='pass' ORDER BY id DESC LIMIT 1",
                        (slug, root_id)).fetchone()
    if not row or not row[0]:
        raise ValueError("缺少已通过的独立实施版本")
    return Path(row[0])


def publish_card(slug, card, reverse=False):
    if not card["checkout"] or card["stage"] != ("done" if reverse else "human"):
        raise ValueError("当前无法应用此版本")
    if not reverse:
        with wb_connect() as c:
            portfolio.admission(sys.modules[__name__],c,slug,dict(card))
            assurance.gate(sys.modules[__name__],c,slug,dict(card))
        quality.verify_files(sys.modules[__name__],slug,card["root_task_id"])
    if reverse and card["publication"] != "applied":
        raise ValueError("此版本未合入")
    source = Path(project_workdir(slug)).resolve()
    if str(source) != card["source_dir"]:
        raise ValueError("主工程目录已改变")
    lock = PROJECT_LOCKS[os.path.normcase(str(source))]
    if not lock.acquire(blocking=False):
        raise ValueError("主工程正在执行任务，请稍后再试")
    try:
        archive = implementation_archive(slug, card["root_task_id"])
        dag.publish(sys.modules[__name__],slug,card,archive,reverse)
    finally:
        lock.release()


def active_attempt(slug, root_id, nid):
    with wb_connect() as c:
        return c.execute("SELECT 1 FROM flow_cards WHERE board_slug=? AND root_task_id=? "
                         "AND current_task_id=? AND stage_status IN ('queued','running')",
                         (slug, root_id, nid)).fetchone() is not None


def last_changes(slug, root_id):
    with wb_connect() as c:
        impl = c.execute("SELECT native_task_id FROM flow_attempts WHERE board_slug=? AND "
                         "root_task_id=? AND stage IN ('impl','node:_join') AND decision='pass' ORDER BY id DESC LIMIT 1",
                         (slug, root_id)).fetchone()
    patch = TMP_DIR / ("changes-" + impl[0].replace(":", "-") + ".json") if impl else None
    return json.loads(patch.read_text(encoding="utf8")) if patch and patch.is_file() else {}


def _execute_local_stage(slug, root_id, stage_id, round_no, nid, cmd, out_file,
                         model, anchor, timeout, brief_file, spec):
    root = Path(anchor).resolve()
    dest = out_file.parent
    folder = dest.parent.parent
    isolated = bool(spec["checkout"])
    evidence = {"calls": 0, "rows": [], "role":spec["role"],"references":spec.get("references",[])}
    # Serialize reads of the working tree with writes in this process.
    with PROJECT_LOCKS[os.path.normcase(str(root))]:
        with FLOW_LOCK:
            if not active_attempt(slug, root_id, nid):
                with wb_connect() as c:
                    c.execute("UPDATE flow_attempts SET decision='stale',ended_at=? "
                              "WHERE board_slug=? AND native_task_id=? AND ended_at IS NULL",
                              (int(time.time()), slug, nid))
                return
            with wb_connect() as c:
                if c.execute("SELECT paused FROM flow_cards WHERE board_slug=? AND current_task_id=?", (slug, nid)).fetchone()[0]:
                    return
                policy=ops.policy(c,slug)
                limit=policy.get("profiles",{}).get(spec["role"],{}).get("limit")
                if portfolio.member_busy(c,slug,spec["role"]):return
                if limit or policy.get("parallel"):
                    running=c.execute("""SELECT COALESCE(json_extract(NULLIF(a.dispatch,''),'$.role'),a.agent) FROM flow_attempts a JOIN flow_cards f USING(board_slug,root_task_id)
                        WHERE board_slug=? AND a.ended_at IS NULL AND (a.stage LIKE 'node:%' OR
                        (f.current_task_id=a.native_task_id AND f.stage_status='running'))""",(slug,)).fetchall()
                    if len(running)>=policy.get("parallel",999) or sum(r[0]==spec["role"] for r in running)>=(limit or 999):
                        return
                if not c.execute("UPDATE flow_cards SET stage_status='running',updated_at=? "
                                 "WHERE board_slug=? AND current_task_id=? AND stage_status='queued' AND paused=0",
                                 (int(time.time()), slug, nid)).rowcount:
                    return
            flow_event(slug, root_id, stage_id, "stage_running", f"直连执行 {model}")
        err = ""
        summary = ""
        try:
            baseline = None
            q = quality.check(sys.modules[__name__],slug,root_id)
            move = spec.get("move")
            if q:
                evidence.update(contract=q["version"], required=q["required"])
                if move and not move.get("manual") and q.get("hold"):
                    raise ValueError("自动接管已暂停")
            if spec["source"] and str(Path(project_workdir(slug)).resolve()) != spec["source"]:
                raise ValueError("项目目录已改变，请先核对派发配置")
            if isolated:
                source = Path(spec["source"])
                if not root.exists() and stage_id != "plan":
                    raise ValueError("独立目录丢失，请从备份恢复")
                if not root.exists():
                    jobs.note(nid, "准备独立 Git 工作区")
                    with PROJECT_LOCKS[os.path.normcase(str(source))]:
                        workspace.capacity(source,1)
                        workspace.prepare(source, root)
                    with (root / ".git/info/exclude").open("a", encoding="utf8") as f:
                        f.write("\n/.stagora-reports/\n")
                if not (root / ".git/stagora-base").is_file():
                    raise ValueError("工作区初始化未完成，请先移走该独立目录再重试策划")
                output = Path(cmd[cmd.index("--out")+1])
                output.parent.mkdir(exist_ok=True, parents=True)
                for original, destination in spec.get("inputs", []):
                    path = Path(destination)
                    if output.parent.resolve() not in path.resolve().parents:
                        raise ValueError("上游文件位置无效")
                    path.parent.mkdir(exist_ok=True)
                    shutil.copyfile(original, path)
                if stage_id in ("review", "verify"):
                    workspace.verify(root, implementation_archive(slug, root_id))
            if not active_attempt(slug, root_id, nid):
                return
            jobs.note(nid, "准备输入与变更基线")
            plan_tree = workspace.tree(root) if isolated and stage_id == "plan" else None
            if q and stage_id=="impl":
                evidence["drivers"]=quality.drivers(root,q)
            if stage_id == "impl":
                prior_delta = last_changes(slug,root_id)
                prior_checks = prior_delta.get("baseline")
                if round_no > 1 and prior_delta.get("hashes") and not move:
                    with brief_file.open("a", encoding="utf8") as f:
                        f.write("\n上次变更线索（以当前目录为准）：\n" + "\n".join(prior_delta["hashes"])[:1200])
                if prior_checks is None:
                    prior_checks=validation.before_changes(root,project_checks(slug),validation.catalog(DATA_DIR,slug),dest,nid)
                try:
                    # Persist the first pre-implementation state even if the CLI exits after writing files.
                    initial = TMP_DIR / f"before-{slug}-{root_id}.json"
                    if initial.is_file():
                        baseline = json.loads(initial.read_text(encoding="utf8"))
                    else:
                        baseline = validation.snapshot(root, folder)
                        ops.atomic(initial,json.dumps(baseline,ensure_ascii=False))
                except (OSError, ValueError, subprocess.SubprocessError):
                    if isolated or initial.exists():
                        raise ValueError("首次实施基线不可用，请检查归档")
                    evidence["warning"] = "Git 基线不可用，需人工核对差异"
            if stage_id in ("review", "verify"):
                delta = last_changes(slug, root_id)
                validation.check_version(root, folder, delta)
                if q:
                    with wb_connect() as c:
                        delta["replay"]=quality.replay(c,slug,root_id,"impl")
                    if stage_id=="verify":
                        delta["replay"].extend(q.get("experiments",[]))
                    evidence["version"]=workspace.version(implementation_archive(slug,root_id))["tree"] if isolated else quality.digest(delta.get("dirty"))
                cfg = project_checks(slug)
                rules=validation.catalog(DATA_DIR, slug)
                if q and stage_id=="review" and delta["replay"]:
                    quality.reproduce(root,cfg,rules,delta,dest,nid,evidence)
                rows = validation.run_checks(root, stage_id, cfg, rules, delta, dest, key=nid)
                rows=[r for r in evidence.get("reproduced",[]) if r["status"]!="pass"]+rows
                evidence["rows"] = rows
                if q:
                    quality.seal_files(dest,evidence)
                evidence["files"] = len(delta.get("files", []))
                evidence["manual"] = not any(r["status"] == "pass" and r["name"] != "Git 差异格式" for r in rows)
                if stage_id=="verify":
                    plan = next((Path(a["path"]) for a in upstream_artifacts(slug,root_id,"verify")
                                 if a["stage"]=="plan"),folder / frozen(slug,root_id)["plan"]["filename"])
                    required = validation.criteria(plan.read_text(encoding="utf8",errors="replace") if plan.exists() else "")
                    with wb_connect() as c:
                        req = c.execute("SELECT title,body FROM flow_cards WHERE board_slug=? AND root_task_id=?",(slug,root_id)).fetchone()
                    required=sorted(set(required+validation.criteria(" ".join(req))))
                    if q:
                        required=q["required"]
                    evidence["coverage"] = validation.coverage(required,rows)
                    if (not required or "待人工" in evidence["coverage"].values()
                            or any(r["status"]=="pass" and not validation.observed(r) for r in rows)):
                        evidence.update(manual=True, warning="验收编号缺失或未覆盖，需人工确认")
                if stage_id=="review" and not delta.get("diff"):
                    evidence.update(manual=True,warning="缺少差异摘录，须人工复核")
                if any(r["status"]=="unknown" for r in rows):
                    evidence["manual"]=True
                if any(r["status"] == "unavailable" for r in rows):
                    raise ValueError("必需检查未执行，请检查环境或超时设置：" +
                                     "、".join(r["name"] for r in rows if r["status"] == "unavailable"))
                failed = [r for r in rows if r["status"] == "fail"]
                if failed:
                    if q:
                        validation.check_version(root,folder,delta)
                        if isolated:
                            workspace.verify(root,implementation_archive(slug,root_id))
                    summary = "本地检查失败：" + "、".join(r["name"] for r in failed)
                    out_file.write_text(validation.report(failed), encoding="utf8")
                elif evidence["manual"] and cfg["strict"]:
                    raise ValueError("没有可用的专项或流程测试，请配置本阶段检查后重试")
                else:
                    if q and stage_id=="verify":
                        quality.require_experiments(q,rows)
                    if evidence["manual"]:
                        evidence.setdefault("warning", "未执行专项或流程测试，必须人工确认")
                    lines = [f"- {r['name']} {r['status']} {r.get('observed', '')}" for r in rows
                             if r["status"] not in ("skip", "unknown")]
                    context = "\n## 平台实测结果\n" + "\n".join(lines)[:1800]
                    if evidence.get("coverage"):
                        context += "\n验收映射："+json.dumps(evidence["coverage"],ensure_ascii=False)[:1200]
                    if evidence.get("warning"):
                        context += "\n" + evidence["warning"]
                    if stage_id == "review":
                        context += "\n## 本次差异摘录（可能截断）\n" + (
                            delta.get("diff") or "未取得差异，按实施摘要标注待核实项，不得推断通过")
                        if not delta.get("diff"):
                            evidence["manual"] = True
                            evidence["warning"] = "无代码差异证据，必须人工复核"
                    if stage_id == "verify" and not any(r.get("observed") for r in rows):
                        evidence["manual"] = True
                        evidence["warning"] = "缺少流程实测输出，必须人工确认"
                    light=spec.get("light")
                    if stage_id=="verify" and light:
                        evidence.update(mode="轻量功能验收",focus=acceptance.focus(" ".join(req))[0])
                        if light["clipped"] or light["manual"]:
                            evidence.update(manual=True,warning="材料含节选或③有待确认项，请核对原话和人工实测清单")
                        context=acceptance.evidence_text(delta,rows,evidence,light["risky"])
                        if (light["plain"] and not light["risky"] and not light["manual"] and not light["clipped"]
                                and not cfg["strict"] and not any(r["stage"]=="verify" for r in rules)
                                and acceptance.exact_text(req["title"],delta)):
                            validation.check_version(root,folder,delta)
                            if isolated:workspace.verify(root,implementation_archive(slug,root_id))
                            summary="单行文案与原话精确匹配，免模型，需人工确认显示"
                            evidence.update(manual=True,warning=summary,tokens=0,mode="文案精确比对")
                            out_file.write_text("## 结论：PASS\n阻塞项: 0\n待人工确认: 1\n建议/范围外: 0\n"+summary+
                                "\n人工实测清单：打开对应界面，核对新文字和排版。",encoding="utf8")
                    with brief_file.open("a", encoding="utf8") as f:
                        f.write(context)
            if not summary:
                if move and move["action"]=="continue":
                    quality.precheck(sys.modules[__name__],root,nid,move["role"],model)
                    if isolated:
                        prior=dest/"interrupted"
                        prior.mkdir()
                        snapshot=workspace.record(root,prior,nid+"-prior")
                        violation=scope_report_note(slug,snapshot["files"])
                        if violation:
                            raise ValueError(violation)
                if move and move["action"]=="takeover":
                    if isolated:
                        workspace.verify(root,implementation_archive(slug,root_id))
                    report=quality.diagnose(sys.modules[__name__],slug,root_id,nid,root,dest,move,q)
                    previous=implementation_archive(slug,root_id) if isolated else None
                    if previous:
                        report+="\n此前补丁摘要："+(previous/"changes.patch").read_text(encoding="utf8",errors="replace")[-3000:]
                    with brief_file.open("a",encoding="utf8") as f:
                        f.write(report)
                with wb_connect() as c:
                    c.execute("BEGIN IMMEDIATE")
                    if not c.execute("""SELECT 1 FROM flow_cards WHERE board_slug=? AND root_task_id=?
                                       AND current_task_id=? AND stage_status='running'""",(slug,root_id,nid)).fetchone():
                        raise ValueError("本轮已失效，未派发模型")
                    if q:
                        quality.ensure_live(sys.modules[__name__],c,slug,root_id,nid)
                        quality.validate_writer(sys.modules[__name__],c,slug,root_id,move)
                    portfolio.admission(sys.modules[__name__],c,slug,dag.load(c,slug,root_id)[0])
                    ops.select_model(c,slug,spec["role"],role_model_options(spec["role"]),model)
                    ops.guard(c,slug,root_id,model)
                    cmd = cmd + ops.runner_limits(c, slug, root_id, evidence, round_no > 1)
                    evidence["calls"] = 1
                    evidence["input_chars"] = len(brief_file.read_text(encoding="utf8"))
                    c.execute("UPDATE flow_attempts SET checks=? WHERE board_slug=? AND native_task_id=? AND ended_at IS NULL",
                              (json.dumps(evidence),slug,nid))


                if spec.get("light"):
                    p=acceptance.run(nid,cmd,brief_file,out_file,timeout)
                else:
                    p = jobs.run(nid, "成员执行 · " + model, cmd, cwd=root, capture_output=True, text=True,
                                       encoding="utf-8", errors="replace", timeout=timeout + 120)
                info = {}
                for line in reversed(p.stdout.splitlines()):
                    if line.strip().startswith("{"):
                        try:
                            info = json.loads(line)
                            break
                        except ValueError:
                            continue
                if isolated and not spec.get("light") and not p.returncode and info.get("ok") and output.is_file():
                    shutil.copyfile(output, out_file)
                evidence.update(ops.usage(info))
                if q:
                    quality.runtime(evidence,info,model)
                if p.returncode or not info.get("ok") or not out_file.is_file() or not out_file.stat().st_size:
                    raise ValueError(info.get("error") or info.get("stderr_tail") or
                                     p.stderr[-600:] or f"成员执行失败（exit {p.returncode}）")
                evidence["output_chars"] = len(out_file.read_text(encoding="utf8", errors="replace"))
                if q and stage_id=="impl":
                    quality.protect(root,q,evidence)
                if q and stage_id=="plan":
                    content=out_file.read_text(encoding="utf8")
                    quality.preflight(sys.modules[__name__],slug,root_id,nid,root,dest,model,content)
                    with wb_connect() as c:
                        c.execute("BEGIN IMMEDIATE")
                        quality.ensure_live(sys.modules[__name__],c,slug,root_id,nid)
                        frozen_q=quality.get(c,slug,root_id)
                        if not frozen_q.get("planRun"):
                            frozen_q.update(planRun=nid,plan=quality.digest(content),
                                required=sorted(set(frozen_q["required"]+validation.criteria(content))),
                                items=frozen_q["items"]+[line[:300] for line in content.splitlines() if validation.criteria(line)])
                            quality.save(c,slug,root_id,frozen_q)
                if plan_tree and plan_tree != workspace.tree(root):
                    raise ValueError("策划阶段修改了工程，请核对独立目录")
                if isolated and stage_id == "impl":
                    jobs.note(nid, "保存本轮 Git 版本")
                    meta = workspace.record(root, dest, nid)
                    evidence["version"] = meta["tree"][:12]
                    evidence["changed"] = meta["files"][:100]
                    if not baseline:
                        raise ValueError("无法读取工作区基线")
                if stage_id == "impl" and baseline:
                    try:
                        delta = validation.changes(root, folder, baseline)
                        delta["baseline"]=prior_checks
                        previous = last_changes(slug, root_id)
                        if previous.get("head") == delta["head"]:
                            # Recheck modules from earlier iterations even if only one fix changed.
                            delta["hashes"] = {**{name:delta["dirty"].get(name,0) for name in previous["hashes"]}, **delta["hashes"]}
                            delta["files"] = sorted(delta["hashes"])
                        evidence["files"] = len(delta["files"])
                        violation=scope_report_note(slug,delta["files"])
                        if violation:
                            raise ValueError(violation + "。本轮改动已保留，需移交对应团队。")
                        (TMP_DIR / ("changes-" + nid.replace(":", "-") + ".json")).write_text(
                            json.dumps(delta, ensure_ascii=False), encoding="utf8")
                    except (ValueError, OSError, subprocess.SubprocessError) as e:
                        raise ValueError(f"差异提取失败：{e}") from e
                if stage_id in ("review", "verify"):
                    validation.check_version(root, folder, delta)
                    if isolated:
                        workspace.verify(root, implementation_archive(slug, root_id))
                note=scope_report_note(slug,evidence.get("changed",[]))
                if note:
                    raise ValueError(note + "。请将此项写入服务端交接报告。")
                summary = ops.clean(info.get("message") or out_file.name)
        except Exception as exc:
            err = ops.clean(f"{type(exc).__name__}: {exc}")[:1000]
        with FLOW_LOCK:
            current = active_attempt(slug, root_id, nid)
            if current and err and stage_id=="impl" and isolated and evidence["calls"] and evidence.get("contract") and not (dest/"version.json").exists():
                try:
                    partial=workspace.record(root,dest,nid)
                    evidence.update(version=partial["tree"],changed=partial["files"][:100])
                except (ValueError,OSError,subprocess.SubprocessError):
                    evidence["warning"]="残留补丁无法归档，需人工核对目录"
            if current and not err:
                try:
                    if q:
                        quality.check(sys.modules[__name__],slug,root_id)
                    latest = folder / (nid.replace(":", "-") + ".tmp")
                    shutil.copyfile(out_file, latest)
                    latest.replace(folder / out_file.name)
                except (ValueError,OSError) as exc:
                    err = str(exc)
            now = int(time.time())
            evidence["log"] = jobs.status(nid)["log"]
            with wb_connect() as c:
                c.execute("UPDATE flow_attempts SET decision=?,summary=?,error=?,checks=?,ended_at=? "
                          "WHERE board_slug=? AND native_task_id=? AND ended_at IS NULL",
                          ("stale" if not current else "fail" if err else "pending", (err or summary)[:600],
                           err, json.dumps(evidence, ensure_ascii=False), now, slug, nid))
                if current and not err:
                    c.execute("UPDATE flow_cards SET stage_status='done',blocked_reason='',waiting_question='',"
                              "updated_at=? WHERE board_slug=? AND current_task_id=?", (now, slug, nid))
            if current and err:
                mark_blocked(slug, root_id, stage_id, err)
                flow_event(slug,root_id,stage_id,"execution_error",f"{nid} 第 {round_no} 轮 · {err}")
    if current and not err:
        # Both completions must get a turn even when another worker has already
        # taken its list of ready cards. The checkout lock has been released.
        with FLOW_LOCK:
            flow_tick()


def create_stage_task(slug: str, card: dict[str, Any], stage_id: str, round_no: int,
                      extra: str = "", parents: list[str] | None = None,
                      model_override: str = "", move=None) -> str:
    """为业务卡创建某一阶段的真实 Hermes 原生任务，返回原生任务 ID。
    注意：不把业务卡根任务设为 --parent，避免原生 dependency_wait 与自动拆解互相死锁。
    """
    root_id = card["root_task_id"]
    with wb_connect() as c:
        current,_ = dag.load(c,slug,root_id)
        if c.execute("SELECT 1 FROM native_pending WHERE slug=? AND rid=?",(slug,root_id)).fetchone():
            raise ValueError("原生交接记录待核对，请重启恢复")
        if current["revision"] != card["revision"] or current["graph"]:
            raise ValueError("任务状态已更新，请刷新")
    definitions=frozen(slug,root_id)
    stage = definitions[stage_id]
    agent = resolve_stage_agent(stage_id, slug)
    profile_name = agent.get("hermes_profile") or agent.get("id") or "default"
    card_title, card_body = card.get("title") or "", card.get("body") or ""
    if root_id.startswith("t_") and (not card_title):
        with kanban_connect(slug) as c:
            root = c.execute("SELECT title,body FROM tasks WHERE id=?", (root_id,)).fetchone()
            if not root:
                raise FileNotFoundError("业务根任务不存在: " + root_id)
            card_title, card_body = root["title"], root["body"] or ""
    meta = ensure_issue_meta(slug, root_id, card_title)
    wd = project_workdir(slug)
    module = safe_dirname(card.get("module") or meta.get("module") or "未分类")
    project_name = board_display_name(slug)
    out_dir = stage_project_dir(slug, module, meta["issue_key"])
    ctx = project_context_block(slug, module, root_id, meta["issue_key"])
    up = upstream_artifacts(slug, root_id, stage_id)
    idx = STAGE_IDS.index(stage_id)
    runtime = agent.get("runtime") or {}
    local_runtime = bool(runtime.get("kind"))
    cfg = load_ai_team_config()
    direct = bool(local_runtime and cfg.get("enabled", True))
    if stage_id == "verify":
        why = verify_preflight(slug, root_id, card)
        if why:
            raise ValueError(why)
    checkout = card.get("checkout") or ""
    with wb_connect() as c:
        if assurance.read(c,slug,"spec",root_id) or assurance.read(c,slug,"queue",root_id):
            if not direct or (not checkout and not project_checks(slug)["isolate"]):
                raise ValueError("新版托管卡需要独立 Git 和直连成员")
            portfolio.admission(sys.modules[__name__],c,slug,card)
        if not direct and quality.get(c,slug,root_id):
            raise ValueError("本卡已启用直连质量检查，不能切换到 Hermes 原生通道")
    if checkout and (not direct or Path(wd).resolve() != Path(card["source_dir"])):
        raise ValueError("此卡绑定独立目录，不能切换到其他项目目录或原生通道")
    if direct:
        if card["stage"] == "draft" and project_checks(slug)["isolate"]:
            if not wd or not (Path(wd) / ".git").exists():
                raise ValueError("请先绑定 Git 工程根目录，或关闭独立模式")
            source = Path(wd).resolve()
            checkout = str(source.parent / (source.name + ".stagora-" + uuid.uuid4().hex[:12]))
        role = str(runtime.get("role") or bound_role_for_stage(stage_id, slug))
        verify_mode = str(load_flow_policy().get("verify_mode") or "light")
        light_verify = (stage_id == "verify" and verify_mode == "light")
        if move:
            role,model_override=move["role"],move["target"]
            agent=dict(agent,id=role,runtime=dict(runtime,role=role))
        eff_override = (model_override or "").strip()
        with wb_connect() as c:
            pool = role_model_options(role)
            eff_override = ops.select_model(c,slug,role,pool if AI_TEAM_SWITCHABLE.get(role) else pool[:1],model_override,eff_override,rid=root_id)
        light_state={}
        brief, brief_file, out_file = build_ai_team_stage_prompt(
            slug, root_id, stage_id, stage, agent, card_title, card_body,
            meta, wd, up, idx, round_no, extra or "", model_override=eff_override,
            module=module, light_verify=light_verify,light_state=light_state)
        if move and move["action"]=="takeover":
            brief="在当前工程修复问题，返回实施报告，不提交 Git。\n"+scope_block(slug)+"\n"+card_title+"\n"+card_body+"\n"+extra
        with wb_connect() as c:
            q=quality.get(c,slug,root_id)
            if not light_verify:
                brief+="\n"+assurance.context(c,slug,root_id)
        if q and not light_verify:
            brief+="\n实施前核对："+str(q.get("opinions",[]))
            brief+="\n冻结验收，不得削弱检查："+str(q["required"])+"\n"+"\n".join(q["items"])[:3000]+"\n"+q.get("note","")
        nid = DIRECT_EXEC_PREFIX + uuid.uuid4().hex[:12]
        archive = out_dir / ".runs" / nid.split(":")[1]
        archive.mkdir(parents=True, exist_ok=False)
        out_file = archive / out_file.name
        unique_brief = TMP_DIR / (brief_file.stem + "-" + archive.name + ".md")
        brief = brief.replace(str(out_dir) + "\n所有交付文件", str(archive) + "\n所有交付文件")
        if stage_id=="plan":
            brief += "\n保留原始需求已有的 AC 编号，覆盖正常主流程与关键异常。"
        unique_brief.write_text(brief, encoding="utf8")
        brief_file = unique_brief
        model = eff_override or role_model_options(role)[0]
        provider = ""
        anchor = wd or str(out_dir.parent.parent)
        if checkout and light_verify:
            anchor=checkout
            inputs=[]
        elif checkout:
            source = Path(wd).resolve()
            anchor = checkout
            brief = brief.replace(wd, checkout)
            brief = brief.replace(checkout + str(archive)[len(wd):], checkout + "/.stagora-reports/" + archive.name)
            brief = brief.replace(checkout + str(out_dir)[len(wd):], checkout + "/.stagora-reports/" + archive.name)
            brief += "\n只在当前独立工程工作，不提交 Git。上游文档仅供读取。"
            inputs = []
            for a in up:
                redirected = a["path"].replace(wd, checkout).replace(
                    checkout + str(out_dir)[len(wd):], checkout + "/.stagora-reports/" + archive.name)
                if redirected in brief:
                    local_copy = Path(checkout) / ".stagora-reports" / archive.name / "inputs" / a["filename"]
                    brief = brief.replace(redirected, str(local_copy))
                    inputs.append([a["path"], str(local_copy)])
            unique_brief.write_text(brief, encoding="utf8")
        spec = dict(role=role, anchor=anchor, model=model, brief=str(brief_file), out=str(out_file),
                    timeout=int(cfg.get("timeout") or 1800), sandbox=cfg.get("docs_sandbox","read-only"),
                    checkout=checkout, source=str(Path(wd).resolve()) if wd else "", inputs=inputs if checkout else [])
        if light_verify:
            spec.update(light=light_state,sandbox="read-only")
        with wb_connect() as c:
            if card["stage"]=="draft":
                quality.freeze(sys.modules[__name__],c,card,definitions)
            if move:
                quality.record(c,slug,root_id,move)
                spec["move"]=move
                if move["action"] in ("takeover","continue") and role=="docs":
                    spec.update(implement=True,sandbox="workspace-write")
            c.execute("INSERT INTO flow_attempts(board_slug,root_task_id,stage,round,native_task_id,"
                      "agent,model,provider,module,created_at,archive) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (slug, root_id, stage_id, round_no, nid, agent.get("id") or profile_name,
                       model, provider, module, int(time.time()), str(archive)))
            c.execute("UPDATE flow_attempts SET dispatch=?,checks=? WHERE board_slug=? AND native_task_id=?",
                      (json.dumps(spec),json.dumps(dict(calls=0,role=role)), slug, nid))
            spec["references"]=assurance.reference_snapshot(c,slug,module,brief)
            if spec["references"]:
                c.execute("UPDATE flow_attempts SET dispatch=? WHERE board_slug=? AND native_task_id=?",(json.dumps(spec),slug,nid))
            c.execute("INSERT OR IGNORE INTO frozen_templates VALUES(?,?,?)",(slug,root_id,json.dumps(definitions)))
            ops.claim(c,card,stage_id,nid,round_no,agent.get("id") or profile_name,checkout,spec["source"])
        flow_event(slug, root_id, stage_id, "stage_dispatched",
                   f"直连派发 {runtime.get('tool') or agent.get('display_name')} · {model}")
        enqueue_stage(slug, root_id, stage_id, round_no, nid, spec)
        return nid
    # 高级回退通道：关闭 ai-team 绑定时才创建 Hermes 原生任务（需要 Hermes Profile 模型）
    native_light=stage_id=="verify" and load_flow_policy().get("verify_mode","light")=="light"
    role_text = acceptance.ROLE if native_light else agent.get("role") or stage["role"]
    if native_light:
        ctx,_=acceptance.build(card_title+"\n"+card_body,up,review_human_items(up),scope_block(slug),extra,{},None,{})
        role_text="按以上轻量验收口径交付，仅允许写入指定验收报告及登记完成。"
        up=[]
        extra=""
    role_text += f"\n必须按文件名 {stage['filename']} 登记本轮交付。"
    if stage_id in ("review","verify"):
        role_text += "\n写明 ## 结论：PASS 或 needs_changes，并分行给出 阻塞项: 数字、待人工确认: 数字、建议/范围外: 数字。"
    prompt = f"""你是游戏研发流程中的「{stage['name']}」阶段执行 Agent（{agent.get('display_name') or profile_name}）。
本任务由 {APP_NAME} 自动派发，属于业务卡 {meta['issue_key']} 的第 {idx + 1}/4 个环节（第 {round_no} 轮）。

{ctx}

## 原始需求（用户原话）
{card_title}
{card_body}

## 本会话归档目录
{out_dir}
所有交付文件请写入此目录（位于项目文件夹 `{wd or '当前工作目录'}` 下），不要写到临时 scratch。

## 本阶段职责
{role_text}

## 上游已通过的交付物（请务必先读取）
""" + ("\n".join(f"- [{u['stage']}] {u['filename']} -> {u['path']}" for u in up)
      if up else "（无上游产物，本阶段为首环节）")
    if extra:
        prompt += "\n\n## 退回意见 / 特别说明\n" + extra
    if native_light:
        prompt=f"{meta['issue_key']} 第 {round_no} 轮\n{ctx}\n归档目录：{out_dir}\n{role_text}"
    delivery="仅交付简短验收结论和人工实测清单" if native_light else stage["deliverable"]
    prompt += f"""

## 本阶段必须交付
{delivery}
完成后必须调用 kanban_complete，传入 artifacts=["<实际文件名>"] 与一行结果摘要（例如决策 pass / needs_changes）。
**artifacts 只能写文件名，不要带任何路径**（例如 artifacts=["plan.md"]，不要写 "D:\\MyProject\\plan.md"）；
否则 Hermes 不会把文件登记为持久附件，下游环节就收不到你的交付物。
只完成本阶段职责，不要越权执行后续环节，不要修改或删除其他阶段的文件。
"""
    title = f"[{project_name}/{module}/{meta['issue_key']}] {stage['name']} · {card_title[:48]}"
    key = f"wb:{slug}:{root_id}:{stage_id}:r{round_no}"
    args = ["kanban", "--board", slug, "create", title,
            "--assignee", profile_name, "--idempotency-key", key, "--json"]
    for pid in (parents or []):
        if pid and not pid.startswith(DIRECT_EXEC_PREFIX):
            args += ["--parent", pid]
    if wd:
        args += ["--workspace", "dir:" + wd]
    provider, model = split_model(agent.get("model", ""), agent.get("provider", ""))
    if local_runtime:
        provider, model = "", ""
    if not local_runtime:
        if model:
            args += ["--model", model]
        if provider and model:
            args += ["--provider", provider]
    body_file = TMP_DIR / f"stage-{slug}-{root_id}-{stage_id}-{round_no}.md"
    body_file.write_text(prompt, encoding="utf-8")
    args += ["--body-file", str(body_file)]
    return native_dispatch.create(sys.modules[__name__],card,args,key,stage=stage_id,number=round_no,
                                  agent=agent.get("id") or profile_name,model=model,provider=provider,
                                  profile=profile_name,module=module,definitions=definitions)


def start_flow(slug: str, root_id: str, auto_dispatch: bool = True) -> dict[str, Any]:
    with wb_connect() as c:
        row = c.execute("SELECT * FROM flow_cards WHERE board_slug=? AND root_task_id=?",
                        (slug, root_id)).fetchone()
        if not row:
            raise FileNotFoundError("业务卡不存在")
        card = dict(row)
        if card["stage"] != "draft" or card["graph"]:
            raise ValueError("该任务已启动流程，请使用重试或退回")
    if root_id.startswith("t_"):
        with kanban_connect(slug) as c:
            if not c.execute("SELECT 1 FROM tasks WHERE id=?", (root_id,)).fetchone():
                raise FileNotFoundError("任务不存在")
    nid = create_stage_task(slug, card, "plan", 1)
    agent = resolve_stage_agent("plan", slug)
    now = int(time.time())
    with wb_connect() as c:
        c.execute(
            "UPDATE flow_cards SET stage='plan',"
            "stage_status=CASE WHEN stage_status='running' THEN 'running' ELSE 'queued' END,"
            "round=1,current_task_id=?,"
            "current_agent=?,native_root_id=COALESCE(native_root_id,?),blocked_reason='',"
            "started_at=?,updated_at=? WHERE board_slug=? AND root_task_id=? AND current_task_id=? AND stage_status IN ('queued','running')",
            (nid, agent.get("id") or "default", nid, now, now, slug, root_id,nid),
        )
    flow_event(slug, root_id, "plan", "started", f"首环节已派发给 {agent.get('display_name') or agent.get('id')}")
    if auto_dispatch and not nid.startswith(DIRECT_EXEC_PREFIX):
        maybe_dispatch(slug, 2, "flow-start")
    return {"ok": True, "stage": "plan", "native_task_id": nid, "agent": agent.get("id")}


def mark_blocked(slug: str, root_id: str, stage: str, reason: str) -> None:
    """按流程策略把阶段标为阻塞或自动向人工提问。"""
    reason = ops.clean(reason)
    with wb_connect() as c:
        c.execute("UPDATE flow_attempts SET ended_at=?,decision='fail',error=? WHERE board_slug=? AND native_task_id=(SELECT current_task_id FROM flow_cards WHERE board_slug=? AND root_task_id=?) AND ended_at IS NULL",
                  (int(time.time()),reason[:600],slug,slug,root_id))
    policy = load_flow_policy()
    waiting = bool(policy.get("pause_on_blocked", True))
    status = "waiting_input" if waiting else "blocked"
    question = (f"「{STAGE_BY_ID.get(stage, {}).get('name', stage)}」遇到问题：{reason}\n"
                 "请补充说明后点「回复并继续」（将重试当前阶段），或点「重试当前阶段」/「退回重做」。") if waiting else ""
    if (looks_like_quota(reason) and stage_runtime(stage, slug)
            and AI_TEAM_SWITCHABLE.get(bound_role_for_stage(stage, slug))):
        opts = role_model_options(bound_role_for_stage(stage, slug))[1:]
        hint = ("疑似模型额度/限流问题：可点「🔄 切换模型重试」显式切换到已登记的备用模型"
                + ("（" + "、".join(opts) + "）" if opts else "（当前未登记备用模型，请先在「Agent 与阶段 → 成员模型方案」添加）")
                + "；工具不会自动换模型。")
        question = (question + "\n" + hint) if waiting else hint
    with wb_connect() as c:
        c.execute("UPDATE flow_cards SET stage_status=?,blocked_reason=?,waiting_question=?,updated_at=? "
                  "WHERE board_slug=? AND root_task_id=?",
                  (status, reason[:1000], question[:1500] if waiting else "", int(time.time()),
                   slug, root_id))
    flow_event(slug, root_id, stage, "question" if waiting else "blocked",
               question[:600] if waiting else reason)


def verify_preflight(slug: str, root_id: str, card: dict[str, Any]) -> str:
    """④ 启动前的 0-token 机械校验：产物齐备、③ 结论可解析。返回空串表示通过。"""
    meta = ensure_issue_meta(slug, root_id, card.get("title") or "")
    module = safe_dirname(card.get("module") or meta.get("module") or "未分类")
    folder = stage_project_dir(slug, module, meta["issue_key"])
    definitions=frozen(slug,root_id)
    files = {a["stage"]: Path(a["path"]) for a in upstream_artifacts(slug, root_id, "verify")}
    if not files:
        with wb_connect() as c:
            if c.execute("SELECT 1 FROM flow_attempts WHERE board_slug=? AND root_task_id=? LIMIT 1",
                         (slug, root_id)).fetchone():
                return "缺少已通过的实施与工程验证记录，请退回实施"
        files = {sid: folder / definitions[sid]["filename"] for sid in ("impl", "review")}
    missing = [definitions[sid]["filename"] for sid in ("impl", "review")
               if sid not in files or not files[sid].is_file() or not files[sid].stat().st_size]
    if missing:
        return "④ 验收前置校验未通过：" + "、".join(missing) + " 缺失或为空，不启动 AI 验收"
    try:
        text = files["review"].read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "④ 验收前置校验未通过：无法读取 review.md"
    result = verdict_from_report(text)
    if result.get("blocking") or (result["verdict"] == "reject" and
                                 (result.get("blocking") != 0 or load_flow_policy()["review_mode"] == "strict")):
        return "工程验证仍有阻塞项，请退回实施"
    if result["verdict"] == "unknown":
        return "④ 验收前置校验未通过：③ 的 review.md 缺少可解析的结论行/三行汇总"
    return ""


def round_guard(card: sqlite3.Row, new_round: int, force: bool = False) -> None:
    max_rounds = int(load_flow_policy().get("max_rounds") or 3)
    if new_round > max_rounds and not force:
        raise ValueError(f"已达最大轮次上限（{max_rounds} 轮）；请人工确认后在请求中勾选强制继续，或调整流程设置中的上限")


def direct_repair(card,rows,manual=False):
    slug,rid=card["board_slug"],card["root_task_id"]
    nid=card["current_task_id"] or "proof:"+uuid.uuid4().hex
    with wb_connect() as c:
        interrupted=manual and card["stage"]=="impl"
        if interrupted:
            if nid in SUBMITTED or jobs.status(nid)["pid"]:
                raise ValueError("原执行尚未退出，请稍后核对")
            a=c.execute("SELECT dispatch,model,error,archive FROM flow_attempts WHERE board_slug=? AND native_task_id=? AND stage='impl' AND ended_at IS NOT NULL",(slug,nid)).fetchone()
        else:
            a=c.execute("SELECT dispatch,model FROM flow_attempts WHERE board_slug=? AND root_task_id=? AND stage='impl' AND decision='pass' ORDER BY id DESC LIMIT 1",(slug,rid)).fetchone()
        if not a or not a[0]:
            raise ValueError("缺少可追溯实施版本，请人工核对")
        actor=[json.loads(a[0])["role"],a[1]]
        move=quality.decide(sys.modules[__name__],c,card,"impl",nid if not manual else "manual:"+uuid.uuid4().hex,
                            rows,actor,card["round"],manual=manual)
        if interrupted and move["action"]=="takeover":
            move.update(action="continue",reason="人工确认中断，保留现有成果继续接管",
                        detail=ops.clean(a["error"])[:600],previous=a["archive"])
        if not manual:
            c.execute("UPDATE flow_attempts SET decision='rejected' WHERE board_slug=? AND native_task_id=?",(slug,nid))
        if move["action"]=="stop":
            if manual:
                raise ValueError(move["reason"])
            c.execute("INSERT OR IGNORE INTO quality_moves VALUES(?,?,?,?)",(slug,rid,nid,json.dumps(move)))
    if move["action"]=="stop":
        mark_blocked(slug,rid,card["stage"],move["reason"]+" · "+move["detail"][:350])
        return
    create_stage_task(slug,card,"impl",card["round"]+1,extra=move["reason"]+"\n"+move["detail"],move=move)


def advance_stage(slug: str, card: sqlite3.Row, native_status_row: sqlite3.Row) -> None:
    with wb_connect() as c:
        if not c.execute("SELECT 1 FROM flow_cards WHERE board_slug=? AND root_task_id=? AND revision=? AND current_task_id=? AND paused=0 AND stage_status IN ('running','queued','done')",
                         (slug,card["root_task_id"],card["revision"],card["current_task_id"])).fetchone():
            return
    stage_id = card["stage"]
    if stage_id not in STAGE_IDS:
        return
    atts = stage_artifacts(slug, card["current_task_id"])
    filename=frozen(slug,card["root_task_id"])[stage_id]["filename"]
    if not any(a["filename"]==filename and a.get("size",1) for a in atts):
        reason = f"「{STAGE_BY_ID[stage_id]['name']}」已结束但未产出持久交付物"
        mark_blocked(slug, card["root_task_id"], stage_id, reason)
        return
    summary = ops.clean((native_status_row["result"] or "").strip())
    with wb_connect() as c:
        ar = c.execute("SELECT created_at,checks,archive FROM flow_attempts WHERE board_slug=? AND native_task_id=?",
                       (slug, card["current_task_id"])).fetchone()
    q=quality.check(sys.modules[__name__],slug,card["root_task_id"])
    if q and stage_id in ("review","verify"):
        rows=json.loads(ar["checks"] or "{}").get("rows",[])
        if any(r["status"]=="fail" for r in rows):
            direct_repair(dict(card),rows)
            return
    verdict = stage_report_verdict(stage_id, atts, int(ar["created_at"]) if ar else 0,filename)
    if stage_id in ("review", "verify"):
        local = json.loads(ar["checks"] or "{}") if ar else {}
        if (verdict["verdict"] == "unknown" or
                (verdict["verdict"] == "pass" and verdict.get("blocking")) or
                (verdict["verdict"] == "reject" and verdict.get("pass_lines")) or
                (ar and (ar["archive"] or not card["current_task_id"].startswith(DIRECT_EXEC_PREFIX)) and any(verdict.get(k) is None for k in ("blocking", "human", "suggest")))):
            reason = verdict.get("reason") or "结论与阻塞项矛盾、缺失或汇总不全，未判通过，请核对报告后重试"
            with wb_connect() as c:
                c.execute("UPDATE flow_attempts SET decision='invalid',error=?,ended_at=? WHERE board_slug=? AND native_task_id=?",
                          (reason,int(time.time()), slug, card["current_task_id"]))
            mark_blocked(slug, card["root_task_id"], stage_id, reason)
            return
        local["manual"] = bool(local.get("manual", True) or verdict.get("human") or verdict["verdict"] == "reject")
        if local["manual"] and not local.get("warning"):
            local["warning"] = "包含待人工确认项，请查阅本轮报告"
        with wb_connect() as c:
            c.execute("UPDATE flow_attempts SET checks=? WHERE board_slug=? AND native_task_id=?",
                      (json.dumps(local, ensure_ascii=False), slug, card["current_task_id"]))
        if verdict.get("path"):
            summary = Path(verdict["path"]).read_text(encoding="utf8", errors="replace")[:600]
    if verdict["verdict"] == "reject":
        policy = load_flow_policy()
        mode = str(policy.get("review_mode") or "blocking_only")
        blocking = verdict.get("blocking")
        conditional = (mode == "blocking_only" and verdict.get("summary_found")
                       and isinstance(blocking, int) and blocking == 0)
        if conditional:
            # 「仅阻塞项退回」：结论不是 PASS，但没有任何 P0/P1 可修阻塞项 → 附条件通过，继续推进
            human_n = verdict.get("human")
            sug_n = verdict.get("suggest")
            note = (f"附条件通过（阻塞项=0，待人工确认={human_n if human_n is not None else '-'}，"
                    f"建议/范围外={sug_n if sug_n is not None else '-'}）；"
                    "待人工确认项已在报告中列明，随人工验收处理")
            flow_event(slug, card["root_task_id"], stage_id, "verdict_conditional_pass", note)
            summary = (summary + "｜" + note).strip("｜")
        else:
            verdict["evidence"] = [summary[:600]] if verdict.get("path") else verdict.get("evidence")
            evidence = "；".join(verdict.get("evidence") or [])[:600]
            with wb_connect() as c:
                c.execute("UPDATE flow_attempts SET decision='rejected',summary=?,ended_at=? "
                          "WHERE board_slug=? AND native_task_id=?",
                          (f"报告结论不通过: {evidence}"[:1000], int(time.time()),
                           slug, card["current_task_id"]))
            if q:
                mark_blocked(slug,card["root_task_id"],stage_id,"AI 报告拒绝，缺少可归责实测，请补充诊断："+evidence)
                return
            if not auto_return_on_verdict(slug, dict(card), stage_id, verdict):
                why = str(verdict.get("guard_reason") or "")[:120]
                msg = (f"「{STAGE_BY_ID[stage_id]['name']}」报告结论不通过"
                       f"（{verdict.get('report') or '本阶段交付物'}）"
                       + (f"：{why}" if why else "") + "，未自动退回，等待人工处理")
                with wb_connect() as c:
                    c.execute("UPDATE flow_cards SET stage_status='waiting_input',blocked_reason=?,"
                              "waiting_question=?,updated_at=? WHERE board_slug=? AND root_task_id=? "
                              "AND current_task_id=?",
                              (msg[:1000], (msg + "\n请查看交付物结论后点「↩ 退回重做」。")[:1500],
                               int(time.time()), slug, card["root_task_id"], card["current_task_id"]))
            return
    with wb_connect() as c:
        c.execute("UPDATE flow_attempts SET decision='pass',summary=?,ended_at=? "
                  "WHERE board_slug=? AND native_task_id=?",
                  (summary[:1000], int(time.time()), slug, card["current_task_id"]))
    flow_event(slug, card["root_task_id"], stage_id, "stage_passed",
               f"交付物: {', '.join(a['filename'] for a in atts[:4])}；{summary[:180]}")
    idx = STAGE_IDS.index(stage_id)
    if idx >= len(STAGE_IDS) - 1:
        now = int(time.time())
        with wb_connect() as c:
            latest = {r["stage"]: json.loads(r["checks"] or "{}") for r in c.execute(
                "SELECT stage,checks FROM flow_attempts WHERE board_slug=? AND root_task_id=? "
                "AND stage IN ('review','verify') AND decision='pass' ORDER BY id", (slug, card["root_task_id"]))}
        auto = (not q and not dict(card).get("checkout") and load_flow_policy().get("auto_complete") == "after_verify" and
                all(latest.get(sid, {}).get("manual", True) is False for sid in ("review", "verify")))
        if auto:
            with wb_connect() as c:
                c.execute("UPDATE flow_cards SET stage='done',stage_status='done',"
                          "current_task_id=NULL,current_agent='',blocked_reason='',"
                          "waiting_question='',updated_at=? WHERE board_slug=? AND root_task_id=?",
                          (now, slug, card["root_task_id"]))
            flow_event(slug, card["root_task_id"], "done", "auto_completed",
                       "④ 功能验收通过，按「自动完成」策略直接完成（仍保留交付物与事件追溯）")
        else:
            with wb_connect() as c:
                c.execute("UPDATE flow_cards SET stage='human',stage_status='waiting_human',"
                          "current_task_id=NULL,current_agent='',blocked_reason='',updated_at=? "
                          "WHERE board_slug=? AND root_task_id=?",
                          (now, slug, card["root_task_id"]))
            flow_event(slug, card["root_task_id"], "human", "await_human", "四环节已完成，等待人工验收")
        return
    next_id = STAGE_IDS[idx + 1]
    if next_id == "verify":
        policy = load_flow_policy()
        why = verify_preflight(slug, card["root_task_id"], dict(card))
        if why:
            now = int(time.time())
            with wb_connect() as c:
                c.execute("UPDATE flow_cards SET stage='verify',stage_status='waiting_input',"
                          "blocked_reason=?,waiting_question=?,updated_at=? "
                          "WHERE board_slug=? AND root_task_id=?",
                          (why[:1000], (why + "\n补齐交付物后点「重试当前阶段」继续。")[:1500],
                           now, slug, card["root_task_id"]))
            flow_event(slug, card["root_task_id"], "verify", "verdict_rejected", why)
            return
        no_flow = str(card["current_task_id"]).startswith(DIRECT_EXEC_PREFIX) and (
            policy.get("verify_mode","light")=="light" and project_scope(slug)["scope"]=="client" and not project_checks(slug)["strict"]
            and not any(r["stage"]=="verify" for r in validation.catalog(DATA_DIR,slug)))
        if no_flow or str(policy.get("verify_mode") or "light") == "skip":
            now = int(time.time())
            with wb_connect() as c:
                c.execute("UPDATE flow_cards SET stage='human',stage_status='waiting_human',"
                          "current_task_id=NULL,current_agent='',blocked_reason='',updated_at=? "
                          "WHERE board_slug=? AND root_task_id=?",
                          (now, slug, card["root_task_id"]))
            flow_event(slug, card["root_task_id"], "human", "verify_skipped",
                       "仅客户端项目未配置流程检查，④ 未执行，须人工实测，禁止据此认定联调成功" if no_flow else
                       "按流程设置跳过 AI 验收，③ 的待人工确认项随报告交人工验收")
            return
    prev_id = card["current_task_id"]
    next_nid=create_stage_task(slug, dict(card), next_id, card["round"], parents=[prev_id])
    if not str(next_nid).startswith(DIRECT_EXEC_PREFIX) and time.time() - LAST_DISPATCH.get(slug, 0) > 6:
        maybe_dispatch(slug, 2, "flow-next")


def flow_tick() -> None:
    if not FLOW_LOCK.acquire(blocking=False):
        return
    try:
        with wb_connect() as c:
            cards = [dict(r) for r in c.execute(
                "SELECT * FROM flow_cards WHERE stage_status IN ('queued','running','waiting_input','done')"
                " AND stage IN ('plan','impl','review','verify') AND NOT EXISTS "
                "(SELECT 1 FROM native_pending WHERE slug=board_slug AND rid=root_task_id)")]
        for card in cards:
            slug, root_id, nid = card["board_slug"], card["root_task_id"], card["current_task_id"]
            if card.get("paused") or card.get("graph"):
                continue
            if card["stage_status"] == "waiting_input":
                continue
            if not nid:
                continue
            try:
                if str(nid).startswith(DIRECT_EXEC_PREFIX):
                    st = card["stage_status"]
                    if st=="queued" and nid not in SUBMITTED:
                        with wb_connect() as c:
                            r=c.execute("SELECT dispatch,decision FROM flow_attempts WHERE board_slug=? AND native_task_id=?",(slug,nid)).fetchone()
                        if not r or not r[0] or r[1]:
                            raise ValueError("队列缺少有效任务单")
                        enqueue_stage(slug,root_id,card["stage"],card["round"],nid,json.loads(r[0]))
                        continue
                    if st in ("queued", "running", "waiting_input"):
                        continue
                    if st == "done":
                        with wb_connect() as c:
                            ar = c.execute(
                                "SELECT summary FROM flow_attempts WHERE board_slug=? AND native_task_id=?",
                                (slug, nid)).fetchone()
                        summary = (ar["summary"] if ar and ar["summary"] else "成员交付已写入项目文件夹")
                        advance_stage(slug, card, {"status": "done", "result": summary})
                        continue
                    if st == "blocked":
                        continue
                    continue
                if card["stage_status"] == "done":
                    continue
                with kanban_connect(slug) as c:
                    nr = c.execute("SELECT status,result FROM tasks WHERE id=?", (nid,)).fetchone()
                if not nr:
                    raise FileNotFoundError("阶段任务不存在: " + nid)
                st = nr["status"]
                if st in ("ready", "todo","pending"):
                    if time.time() - LAST_DISPATCH.get(slug, 0) > 6:
                        maybe_dispatch(slug, 2, "flow-poll")
                    continue
                if st in ("running","in_progress"):
                    with wb_connect() as c:
                        c.execute("UPDATE flow_cards SET stage_status='running',updated_at=? "
                                  "WHERE board_slug=? AND root_task_id=? AND stage_status!='running'",
                                  (int(time.time()), slug, root_id))
                    continue
                if st == "done":
                    advance_stage(slug, card, nr)
                    continue
                reason = f"Hermes 原生任务状态为 {st}，需要人工介入或重试"
                detail = str(nr["result"] or "")[:400]
                if detail:
                    reason += "；阶段任务结果：" + detail
                mark_blocked(slug, root_id, card["stage"], reason)
            except Exception as e:
                with wb_connect() as c:
                    latest,_=dag.load(c,slug,root_id)
                    if (latest["current_task_id"]!=nid or latest["revision"]!=card["revision"]
                            or c.execute("SELECT 1 FROM native_pending WHERE slug=? AND rid=?",(slug,root_id)).fetchone()):
                        flow_event(slug,root_id,card["stage"],"handoff_error",ops.clean(e))
                        continue
                reason = f"推进器异常: {type(e).__name__}: {e}"
                mark_blocked(slug, root_id, card["stage"], reason[:500])
                flow_event(slug, root_id, card["stage"], "error", reason)
    finally:
        FLOW_LOCK.release()


def flow_engine_loop() -> None:
    while True:
        try:
            for callback in (flow_tick,lambda:dag.tick(sys.modules[__name__]),lambda:portfolio.tick(sys.modules[__name__]),lambda:portfolio.auto_tests(sys.modules[__name__])):
                try:callback()
                except Exception as error:
                    with (LOGS_DIR/"scheduler.log").open("a",encoding="utf8") as log:
                        log.write(f"{int(time.time())} {type(error).__name__} {ops.clean(error)}\n")
        except Exception as exc:
            with (LOGS_DIR/"scheduler.log").open("a",encoding="utf8") as log:
                log.write(f"{int(time.time())} {type(exc).__name__} {ops.clean(exc)}\n")
        time.sleep(4)


# ---------------------------------------------------------------------------
# HTTP 服务
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "Stagora/8.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        line = ops.clean(f"[{time.strftime('%H:%M:%S')}] {self.address_string()} {fmt % args}")
        try:
            with (LOGS_DIR / "access.log").open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    def _send(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        try:
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            pass

    def json(self, data: Any, status: int = 200) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"),
                   "application/json; charset=utf-8")

    def error(self, status: int, msg: str) -> None:
        self.json({"ok": False, "error": ops.clean(msg)}, status)

    def body_json(self) -> dict[str, Any]:
        origin=self.headers.get("Origin","")
        if origin and origin not in (f"http://127.0.0.1:{self.server.server_port}",f"http://localhost:{self.server.server_port}"):
            raise ValueError("仅接受本机工作台请求")
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length>8000000:
            raise ValueError("请求内容过长")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            obj = json.loads(raw.decode("utf-8"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            raise ValueError("请求体不是合法 JSON")

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if path.startswith("/api/"):
                self.api_get(path, query)
            else:
                self.static(path)
        except FileNotFoundError as e:
            self.error(404, str(e))
        except ValueError as e:
            self.error(400, str(e))
        except Exception as e:
            self.error(500, f"{type(e).__name__}: {e}")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        try:
            data = self.body_json()
            if path=="/api/stop":
                if self.headers.get("Origin") or data.get("pid")!=os.getpid():
                    raise ValueError("请使用本机停止脚本")
                with FLOW_LOCK, wb_connect() as c:
                    if SUBMITTED or c.execute("SELECT 1 FROM flow_cards WHERE stage_status IN ('queued','running') OR (graph!='' AND stage NOT IN ('human','done') AND paused=0) LIMIT 1").fetchone() or c.execute("SELECT 1 FROM flow_attempts WHERE ended_at IS NULL AND stage LIKE 'node:%'").fetchone():
                        raise ValueError("请先停止活动执行并暂停协作父卡")
                    self.server.stopping=True
                    self.json({"ok":True})
                    threading.Thread(target=self.server.shutdown,daemon=True).start()
                return
            if "/flow/" in path or path.endswith(("/issues","/studio")):
                with FLOW_LOCK:
                    self.api_post(path, data)
            else:
                self.api_post(path, data)
        except FileNotFoundError as e:
            self.error(404, str(e))
        except ValueError as e:
            self.error(400, str(e))
        except Exception as e:
            self.error(500, f"{type(e).__name__}: {e}")

    def do_PATCH(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        try:
            with FLOW_LOCK:
                self.api_patch(urllib.parse.unquote(parsed.path), self.body_json(),
                               urllib.parse.parse_qs(parsed.query))
        except FileNotFoundError as e:
            self.error(404, str(e))
        except ValueError as e:
            self.error(400, str(e))
        except Exception as e:
            self.error(500, f"{type(e).__name__}: {e}")

    def static(self, path: str) -> None:
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        target = (WEB_DIR / rel).resolve()
        if WEB_DIR.resolve() not in target.parents and target != WEB_DIR.resolve():
            raise ValueError("非法静态路径")
        if not target.is_file():
            raise FileNotFoundError("文件不存在")
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)

    # --- GET /api ---
    def api_get(self, path: str, query: dict[str, list[str]]) -> None:
        m = re.fullmatch(r"/api/boards/([^/]+)/activity", path)
        if m:
            self.json(board_activity(urllib.parse.unquote(m.group(1))))
            return
        if path == "/api/archived-boards":
            self.json({"ok": True, "boards": archived_boards()})
            return
        if path == "/api/modules":
            self.json({"ok": True, "modules": load_modules()})
            return
        if path == "/api/ai-team/status":
            self.json(ai_team_status(deep=bool(query.get("deep"))))
            return
        if path == "/api/agents":
            board = (query.get("board") or [""])[0].strip()
            reg = load_registry()
            if query.get("refresh"):
                refresh_scan_async(force=True)
            agents = []
            for a in reg["agents"]:
                item = dict(a)
                item["credentials"] = credential_status(str(a.get("hermes_profile") or a.get("id") or "default"))
                agents.append(item)
            self.json({
                "ok": True,
                "agents": agents,
                "stage_agents": stage_agents_for(board) if board else reg["stage_agents"],
                "default_stage_agents": reg["stage_agents"],
                "stage_agents_scope": ("project" if board and project_agents(board)["team_configured"]
                                       else "inherited"),
                "board": board,
                "stages": STAGE_DEFS,
                "registry_path": str(AGENTS_JSON),
                "installed": discover_installed_agents(),
                "skills": list_skills(),
                "mcp": list_mcp(),
                "scan": {"refreshing": _SCAN_STATE["running"],
                         "ts": _SCAN_STATE["ts"], "error": _SCAN_STATE["error"]},
                "project_agents": project_agents(board) if board else None,
                "project_skills": project_local_skills(board) if board else [],
                "workdir": project_workdir(board) if board else "",
            })
            return
        if path == "/api/agents/export":
            self._send(200, AGENTS_JSON.read_bytes() if AGENTS_JSON.is_file() else b"{}",
                       "application/json; charset=utf-8",
                       {"Content-Disposition": f'attachment; filename="{APP_NAME.lower()}-agents.json"'})
            return
        if path == "/api/agents/template":
            self.json({
                "ok": True,
                "usage": "把本机已安装 Agent 整理成下面结构的 JSON，通过『导入 Agent 配置』粘贴进来，或直接将本文件写入 data/agents.json 后刷新页面。hermes_profile 必须是 Hermes 可执行的 profile 名（可先用 hermes import-agent 导入 Claude Code / Codex / Cursor）。",
                "config": {
                    "version": 1,
                    "stage_agents": {"plan": "planner", "impl": "dev", "review": "reviewer", "verify": "qa"},
                    "agents": [
                        {"id": "planner", "display_name": "策划 Agent", "hermes_profile": "planner",
                         "model": "claude-opus-4.6", "provider": "anthropic",
                         "role": "负责输出方案文档、验收标准与测试用例", "enabled": True},
                        {"id": "dev", "display_name": "开发 Agent", "hermes_profile": "dev",
                         "model": "deepseek-chat", "provider": "deepseek",
                         "role": "按方案实施开发", "enabled": True}
                    ],
                },
            })
            return
        if path == "/api/fs":
            raw = (query.get("path") or [""])[0].strip()
            drives = [f"{chr(c)}:\\" for c in range(65, 91) if os.path.isdir(f"{chr(c)}:\\")]
            if raw:
                p = Path(os.path.normpath(os.path.expanduser(raw)))
                if not p.is_absolute() or not p.is_dir():
                    raise FileNotFoundError("目录不存在: " + raw)
                current = str(p)
                parent = str(p.parent) if p.parent != p else ""
                dirs = []
                try:
                    for x in sorted(p.iterdir(), key=lambda s: s.name.lower()):
                        if not x.is_dir():
                            continue
                        if x.name.startswith("$") or x.name.lower() in ("system volume information", "recycle.bin"):
                            continue
                        dirs.append({"name": x.name, "path": str(x)})
                except PermissionError:
                    pass
            else:
                current = ""
                parent = ""
                dirs = [{"name": d, "path": d} for d in drives]
            self.json({"ok": True, "path": current, "parent": parent, "drives": drives, "dirs": dirs})
            return
        if path == "/api/health":
            self.json({
                "ok": True, "phase": 8, "build":"8.0", "hermes_home": str(HERMES_HOME),
                "hermes_exe": HERMES_EXE, "gateway": gateway_status(),
                "profiles": profiles(), "boards": len(list_boards()),
                "columns": COLUMNS, "stages": STAGE_DEFS,
                "status_labels": STATUS_LABEL,
                "dispatch_history": DISPATCH_HISTORY[:8],
            })
            return
        if path == "/api/boards":
            self.json({"ok": True, "boards": list_boards(), "gateway": gateway_status()})
            return
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 3 and parts[0] == "api" and parts[1] == "boards":
            slug = parts[2]
            board_dir(slug)
            if len(parts) == 3:
                b = next((x for x in list_boards() if x["slug"] == slug), None)
                if not b:
                    raise FileNotFoundError("项目不存在: " + slug)
                self.json({"ok": True, "board": b, "scope": project_scope(slug),
                           "policy": load_flow_policy(), "templates": load_flow_templates()})
                return
            if len(parts)==7 and parts[3]=="proof":
                rid,run,filename=parts[4:]
                if not re.fullmatch("[0-9a-f]{32}",run) or filename not in ("screen.png","server.log","result.json"):
                    raise ValueError("取证路径无效")
                with wb_connect() as c:
                    card,_=dag.load(c,slug,rid)
                    matrix=assurance.matrix(sys.modules[__name__],c,slug,card)
                    rows=matrix.get("results",{}).values()
                    if not any(row.get("run")==run and filename in row.get("seal",{}) for row in rows):
                        raise ValueError("未找到本卡当前证据")
                file=DATA_DIR/"proof"/run/filename
                if not file.resolve().is_relative_to(DATA_DIR.resolve()) or file.stat().st_size>10000000:
                    raise ValueError("请在本地核对文件")
                self._send(200,file.read_bytes(),"image/png" if filename=="screen.png" else "text/plain; charset=utf-8")
                return
            if len(parts)==4 and parts[3]=="studio":
                if "poll" in query:
                    with wb_connect() as c:
                        row=c.execute("SELECT revision FROM flow_cards WHERE board_slug=? AND root_task_id=?",
                                      (slug,query.get("card",[""])[0])).fetchone()
                    if not row:
                        raise ValueError("卡片不存在")
                    self.json({"ok":True,"revision":row[0]})
                    return
                self.json(dag.view(sys.modules[__name__],slug,query.get("card",[""])[0], "space" in query))
                return
            if len(parts) == 4 and parts[3] == "checks":
                self.json({"ok": True, "checks": project_checks(slug)})
                return
            if len(parts) == 4 and parts[3] == "issues":
                self.json({"ok": True, "issues": list_issues(slug), "columns": COLUMNS})
                return
            if len(parts) == 5 and parts[3] == "issues":
                self.json({"ok": True, "issue": get_issue_detail(slug, parts[4])})
                return
            if len(parts) == 6 and parts[3] == "attachments":
                content, ctype = read_attachment(slug, parts[4], parts[5])
                self._send(200, content, ctype)
                return
        if path == "/api/dispatch-log":
            with wb_connect() as c:
                rows = [dict(r) for r in c.execute(
                    "SELECT * FROM dispatch_log ORDER BY id DESC LIMIT 20")]
            self.json({"ok": True, "history": rows})
            return
        self.error(404, "未知接口")

    # --- POST /api ---
    def api_post(self, path: str, data: dict[str, Any]) -> None:
        if getattr(self.server,"stopping",False):
            raise ValueError("服务正在停止")
        parts = [p for p in path.split("/") if p]
        if parts == ["api", "agents", "import"]:
            cfg = data.get("config") or data
            if isinstance(cfg, str):
                try:
                    cfg = json.loads(cfg)
                except Exception:
                    raise ValueError("配置 JSON 解析失败")
            if not isinstance(cfg, dict) or not isinstance(cfg.get("agents"), list):
                raise ValueError("配置必须包含 agents 数组")
            reg = load_registry()
            seen = set()
            for raw in cfg["agents"]:
                if not isinstance(raw, dict):
                    continue
                aid = str(raw.get("id") or raw.get("name") or "").strip().lower()
                if not AGENT_ID_RE.fullmatch(aid):
                    continue
                prov, model = split_model(str(raw.get("model") or ""), str(raw.get("provider") or ""))
                hp = str(raw.get("hermes_profile") or aid).strip().lower()
                if not re.fullmatch(r"[a-z0-9_-]{1,64}", hp):
                    hp = aid
                entry = {
                    "id": aid, "display_name": str(raw.get("display_name") or aid).strip(),
                    "hermes_profile": hp, "role": str(raw.get("role") or "").strip(),
                    "model": model, "provider": prov,
                    "source": str(raw.get("source") or "imported"),
                    "enabled": bool(raw.get("enabled", True)),
                    "updated_at": int(time.time()),
                }
                reg["agents"] = [a for a in reg["agents"] if a.get("id") != aid]
                reg["agents"].append(entry)
                seen.add(aid)
            sa = cfg.get("stage_agents") or {}
            if isinstance(sa, dict):
                for k in STAGE_IDS:
                    v = str(sa.get(k) or "").strip().lower()
                    if v in seen or any(a["id"] == v for a in reg["agents"]):
                        reg["stage_agents"][k] = v
            save_registry(reg)
            clear_agent_cache()
            self.json({"ok": True, "agents": reg["agents"], "stage_agents": reg["stage_agents"],
                       "imported": len(seen)})
            return
        if (len(parts) == 4 and parts[0] == "api" and parts[1] == "agents"
                and parts[3] == "sync-credentials"):
            reg = load_registry()
            agent = next((a for a in reg["agents"] if a.get("id") == parts[2]), None)
            if not agent:
                raise FileNotFoundError("Agent 不存在: " + parts[2])
            result = sync_profile_credentials(str(agent.get("hermes_profile") or parts[2]))
            clear_agent_cache()
            self.json({"ok": True, "agent": parts[2], "synced": result["synced"],
                       "status": result["status"]})
            return
        if parts == ["api", "agents", "discover"]:
            # 同步只做极快的目录探测；Hermes Profile / 技能 / MCP 全部交给后台刷新，
            # 避免按钮点下去卡 2 分钟无提示。
            clear_agent_cache()
            reg = load_registry()
            self.json({"ok": True, "installed": discover_installed_agents(),
                       "agents": reg["agents"],
                       "scan": {"refreshing": _SCAN_STATE["running"],
                                "ts": _SCAN_STATE["ts"], "error": _SCAN_STATE["error"]}})
            return
        if parts == ["api", "agents", "import-hermes"]:
            kind = str(data.get("kind") or "").strip()
            if kind not in ("claude-code", "codex", "cursor", "openclaw"):
                raise ValueError("不支持的导入源")
            dry = bool(data.get("dry_run", True))
            args = ["import-agent", kind] + (["--dry-run"] if dry else ["--yes"])
            code, out = run_hermes(args, timeout=180)
            if code != 0 and "not loaded" in out:
                code2, out2 = run_hermes(["plugins", "install", "agent-importers"], timeout=240)
                if code2 == 0:
                    code, out = run_hermes(args, timeout=180)
            self.json({"ok": code == 0, "code": code, "output": out[:2500]})
            return
        if parts == ["api", "agents"]:
            name = str(data.get("name") or "").strip().lower()
            if not AGENT_ID_RE.fullmatch(name):
                raise ValueError("Agent 标识仅支持小写字母开头，2-40 位小写字母/数字/下划线/连字符")
            reg = load_registry()
            if any(a["id"] == name for a in reg["agents"]):
                raise ValueError("Agent 已存在: " + name)
            role = str(data.get("role") or "").strip()
            args = ["profile", "create", name, "--clone-from", "default"]
            if role:
                args += ["--description", role]
            code, out = run_hermes(args, timeout=120)
            if code != 0:
                raise ValueError(out or "创建 Hermes Profile 失败")
            prov, model = split_model(str(data.get("model") or ""), str(data.get("provider") or ""))
            if not model:
                p = next((x for x in list_agents(force=True) if x["name"] == name), {})
                prov, model = split_model(p.get("model", ""))
            reg["agents"].append({
                "id": name, "display_name": str(data.get("display_name") or name).strip(),
                "hermes_profile": name, "role": role, "model": model, "provider": prov,
                "source": "manual", "enabled": True, "updated_at": int(time.time()),
            })
            save_registry(reg)
            clear_agent_cache()
            # 关键：Hermes 的 profile 凭证是隔离的，--clone-from default 不会复制 API key。
            # 新建 Agent 后自动同步本机凭证，否则阶段任务会 AuthError 崩溃。
            cred = sync_profile_credentials(name)
            self.json({"ok": True, "name": name, "output": out[:400],
                       "credentials": cred["synced"]}, 201)
            return
        if parts == ["api", "mcp"]:
            name = str(data.get("name") or "").strip()
            if not re.fullmatch(r"[a-zA-Z0-9_-]{2,40}", name):
                raise ValueError("MCP 名称仅支持字母、数字、下划线和连字符")
            url = str(data.get("url") or "").strip()
            command = str(data.get("command") or "").strip()
            if url:
                args = ["mcp", "add", name, "--url", url]
            elif command:
                args = ["mcp", "add", name, "--command", command]
            else:
                raise ValueError("请填写 MCP 服务 URL 或启动命令")
            code, out = run_hermes(args, timeout=90)
            if code != 0:
                raise ValueError(out or "添加 MCP 失败")
            _AGENT_CACHE["mcp_ts"] = 0
            self.json({"ok": True, "name": name, "output": out[:400]}, 201)
            return
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "mcp" and parts[3] == "toggle":
            code, out = run_hermes(["mcp", "enable" if data.get("enabled") else "disable", parts[2]], timeout=60)
            if code != 0:
                raise ValueError(out or "切换 MCP 状态失败")
            _AGENT_CACHE["mcp_ts"] = 0
            self.json({"ok": True, "output": out[:400]})
            return
        if parts == ["api", "fs", "mkdir"]:
            parent = normalize_workdir(str(data.get("parent") or ""), create=False)
            if not parent:
                raise ValueError("请先选择父目录")
            name = str(data.get("name") or "").strip()
            if not name or "/" in name or "\\" in name or name in (".", ".."):
                raise ValueError("文件夹名称不合法")
            target = Path(parent) / name
            target.mkdir(parents=True, exist_ok=True)
            self.json({"ok": True, "path": str(target)}, 201)
            return
        if len(parts) == 2 and parts == ["api", "boards"]:
            workdir = normalize_workdir(str(data.get("workdir") or ""), create=bool(data.get("create_folder")))
            slug = str(data.get("slug") or "").strip()
            if not slug:
                folder = Path(workdir).name if workdir else ""
                base = re.sub(r"[^a-z0-9]+", "-", folder.lower()).strip("-")[:36] or "proj"
                slug = base
                n = 2
                while (BOARDS_DIR / slug / "kanban.db").is_file():
                    slug = f"{base}-{n}"
                    n += 1
            if not SLUG_RE.fullmatch(slug):
                raise ValueError("看板 slug 只支持字母、数字、点、下划线和连字符")
            args = [
                "kanban", "boards", "create", slug,
                "--name", str(data.get("name") or slug),
                "--description", str(data.get("description") or ""),
            ]
            if workdir:
                args += ["--default-workdir", workdir]
            code, out = run_hermes(args, timeout=60)
            if code != 0:
                raise ValueError(out or "创建看板失败")
            name_ascii = re.sub(r"[^A-Z0-9]", "", str(data.get("name") or "").upper())
            prefix_fallback = (name_ascii if re.match(r"^[A-Z]", name_ascii) else
                               re.sub(r"[^A-Z0-9]", "", slug.upper()))[:4] or "PROJ"
            prefix = re.sub(r"[^A-Z0-9]", "", str(data.get("prefix") or "").upper())[:8] or prefix_fallback
            sc = str(data.get("scope") or "both").strip()
            if sc not in SCOPE_OPTIONS:
                sc = "both"
            note = str(data.get("scope_note") or "").strip()[:2000]
            with wb_connect() as c:
                c.execute(
                    "INSERT OR REPLACE INTO project_meta(board_slug,prefix,description,workdir,scope,scope_note,created_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (slug, prefix, str(data.get("description") or ""), workdir, sc, note,
                     int(time.time())),
                )
            self.json({"ok": True, "slug": slug, "workdir": workdir, "output": out}, 201)
            return
        if parts == ["api", "modules"]:
            ms = load_modules()
            action = str(data.get("action") or "").strip().lower()
            name = str(data.get("name") or "").strip()
            if action == "add":
                if not name or len(name) > 24:
                    raise ValueError("模块名需为 1-24 字")
                if name in ms:
                    raise ValueError("模块已存在: " + name)
                ms.append(name)
            elif action == "rename":
                new_name = str(data.get("new_name") or "").strip()
                if name == "未分类" or name not in ms:
                    raise ValueError("该模块不可改名")
                if not new_name or len(new_name) > 24:
                    raise ValueError("模块名需为 1-24 字")
                if new_name in ms:
                    raise ValueError("模块已存在: " + new_name)
                ms[ms.index(name)] = new_name
            elif action == "delete":
                if name == "未分类" or name not in ms:
                    raise ValueError("该模块不可删除")
                ms.remove(name)
            elif action == "move":
                if name not in ms:
                    raise ValueError("模块不存在")
                i = ms.index(name)
                j = i - 1 if str(data.get("direction") or "up") == "up" else i + 1
                if 0 <= j < len(ms):
                    ms[i], ms[j] = ms[j], ms[i]
            else:
                raise ValueError("未知模块操作")
            self.json({"ok": True, "modules": save_modules(ms)})
            return
        if parts == ["api", "ai-team", "config"]:
            cfg = load_ai_team_config()
            for k in ("enabled", "docs_sandbox", "timeout", "codex_bin_dir", "workbuddy_model", "bind_stages"):
                if k in data:
                    cfg[k] = data[k]
            if "role_models" in data:
                if not isinstance(data["role_models"], dict):
                    raise ValueError("role_models 必须是对象")
                cfg["role_models"] = normalize_role_models(data["role_models"])
            elif "workbuddy_model" in data:
                # 旧界面只改单个字段时，同步 workbuddy 主模型
                wb_item = dict(cfg["role_models"].get("workbuddy") or {})
                wb_item["model"] = str(data["workbuddy_model"] or "").strip() or AI_TEAM_DEFAULT_MODELS["workbuddy"]
                cfg["role_models"]["workbuddy"] = wb_item
            if cfg.get("docs_sandbox") not in ("read-only", "danger-full-access"):
                raise ValueError("docs_sandbox 仅支持 read-only 或 danger-full-access")
            if cfg.get("docs_sandbox") == "danger-full-access" and not data.get("confirm_sandbox"):
                raise ValueError("切换到 danger-full-access 需明确确认（任务单仍要求严格只读并做零写入自证）")
            try:
                cfg["timeout"] = max(60, min(5400, int(cfg.get("timeout") or 1800)))
            except Exception:
                raise ValueError("timeout 必须是整数秒")
            save_ai_team_config(cfg)
            self.json({"ok": True, "status": ai_team_status()})
            return
        if parts == ["api", "ai-team", "check"]:
            self.json(ai_team_status(deep=True))
            return
        if parts == ["api", "flow-policy"]:
            self.json({"ok": True, "policy": save_flow_policy(data)})
            return
        if parts == ["api", "flow-templates"]:
            self.json({"ok": True, "templates": save_flow_templates(data.get("templates") or [])})
            return
        if (len(parts) == 4 and parts[0] == "api" and parts[1] == "boards"
                and parts[3] in ("archive", "restore")):
            slug = parts[2]
            if parts[3] == "archive":
                self.json({"ok": True, "archived": True, "output": archive_board(slug)})
            else:
                self.json({"ok": True, "restored": True, "snapshot": restore_board(slug)})
            return
        if len(parts) < 3 or parts[0] != "api" or parts[1] != "boards":
            self.error(404, "未知接口")
            return
        slug = parts[2]
        board_dir(slug)
        if len(parts)==4 and parts[3]=="studio":
            self.json(dag.action(sys.modules[__name__],slug,data))
            return
        if len(parts) == 4 and parts[3] == "checks":
            cfg = {"isolate": bool(data.get("isolate")), "git": bool(data.get("git")), "strict": bool(data.get("strict")),
                   "timeout": min(3600, max(1, int(data.get("timeout", 300))))}
            with wb_connect() as c:
                c.execute("INSERT OR REPLACE INTO project_checks VALUES(?,?)", (slug, json.dumps(cfg)))
            self.json({"ok": True, "checks": project_checks(slug)})
            return
        if len(parts) == 4 and parts[3] == "scope":
            sc = str(data.get("scope") or "both").strip()
            if sc not in SCOPE_OPTIONS:
                raise ValueError("未知修改范围: " + sc)
            note = str(data.get("scope_note") or "").strip()[:2000]
            if sc == "custom" and not note:
                raise ValueError("自定义约束需要填写补充说明")
            with wb_connect() as c:
                c.execute("INSERT OR IGNORE INTO project_meta(board_slug,prefix,created_at) VALUES(?,?,?)",
                          (slug, board_prefix(slug, slug).upper(), int(time.time())))
                c.execute("UPDATE project_meta SET scope=?,scope_note=? WHERE board_slug=?",
                          (sc, note, slug))
            self.json({"ok": True, "scope": project_scope(slug)})
            return
        # /api/boards/{slug}/flow/{task_id}/{action}
        if len(parts) == 6 and parts[3] == "flow":
            root_id, action = parts[4], parts[5]
            with wb_connect() as c:
                card = c.execute("SELECT * FROM flow_cards WHERE board_slug=? AND root_task_id=?",
                                 (slug, root_id)).fetchone()
            if not card:
                raise ValueError("此卡未纳入四环节流程")
            if "revision" not in data or "expected" not in data:
                raise ValueError("请刷新页面后操作最新卡片")
            with wb_connect() as c:
                if c.execute("SELECT 1 FROM native_pending WHERE slug=? AND rid=?",(slug,root_id)).fetchone():
                    raise ValueError("原生任务交接中断，请重启核对")
            if action in ("quality","takeover"):
                if data["revision"]!=card["revision"] or data["expected"]!=(card["current_task_id"] or ""):
                    raise ValueError("任务已更新，请刷新")
                with wb_connect() as c:
                    c.execute("BEGIN IMMEDIATE")
                    card,g=dag.load(c,slug,root_id)
                    q=quality.get(c,slug,root_id)
                    if not q or card["revision"]!=data["revision"] or card["stage"]=="done":
                        raise ValueError("无有效质量快照或版本已变化")
                    if action=="quality":
                        if "hold" in data:
                            q["hold"]=bool(data["hold"])
                        if "note" in data:
                            q["note"]=ops.clean(data["note"])[:1800]
                        quality.save(c,slug,root_id,q)
                        c.execute("UPDATE flow_cards SET updated_at=? WHERE board_slug=? AND root_task_id=?",(int(time.time()),slug,root_id))
                    else:
                        if card["paused"] or card["stage_status"] not in ("blocked","waiting_input") or c.execute(
                                "SELECT 1 FROM flow_attempts WHERE board_slug=? AND root_task_id=? AND ended_at IS NULL",(slug,root_id)).fetchone():
                            raise ValueError("请等待执行完全停止并核对工作目录")
                        if g.get("trial"):
                            raise ValueError("独立试验请分别重跑或人工选择，不能跨方案接管")
                        key=data.get("key","")
                        if g and (key not in g["nodes"] or g["nodes"][key]["state"]!="failed"):
                            raise ValueError("请选择失败节点")
                        run=g["nodes"][key]["run"] if g else card["current_task_id"]
                        a=c.execute("SELECT checks FROM flow_attempts WHERE board_slug=? AND native_task_id=?",(slug,run)).fetchone()
                        rows=json.loads(a[0] or "{}").get("rows",[])
                        if g:
                            quality.graph_move(sys.modules[__name__],c,card,g,key,rows,True)
                            dag.store(c,card,g,"手动接管 "+key)
                if action=="takeover" and not g:
                    direct_repair(card,rows,True)
                flow_event(slug,root_id,card["stage"],"intervention",action+" "+q.get("note","")[:200])
                self.json({"ok":True})
                return
            dag.validate_action(card,action,data)
            if action=="start":
                self.json(start_flow(slug,root_id,auto_dispatch=bool(data.get("auto_dispatch",True))))
                return
            now = int(time.time())
            if action in ("return", "retry") and card["stage_status"] not in ("blocked", "waiting_input", "waiting_human"):
                raise ValueError("当前状态不允许退回或重试")
            if "expected" in data and data["expected"] != (card["current_task_id"] or ""):
                raise ValueError("当前执行已改变，请刷新后操作")
            if action == "cancel":
                cancel_stage(slug, card)
                self.json({"ok": True})
                return
            if action == "revert" or (action == "approve" and card["checkout"]):
                if data.get("workspace") != card["checkout"]:
                    raise ValueError("请刷新页面并确认独立工作区")
                publish_card(slug, card, action == "revert")
                flow_event(slug, root_id, card["stage"], action, "已撤销代码" if action == "revert" else "独立版本已合入主工程")
                self.json({"ok": True})
                return
            if action == "pause":
                reason = str(data.get("reason") or "").strip() or "人工暂停"
                with wb_connect() as c:
                    c.execute("UPDATE flow_cards SET paused=1,pause_reason=?,updated_at=? "
                              "WHERE board_slug=? AND root_task_id=?",
                              (reason[:500], now, slug, root_id))
                flow_event(slug, root_id, card["stage"], "paused", reason)
                self.json({"ok": True, "paused": True})
                return
            if action == "resume":
                with wb_connect() as c:
                    c.execute("UPDATE flow_cards SET paused=0,pause_reason='',updated_at=? "
                              "WHERE board_slug=? AND root_task_id=?",
                              (now, slug, root_id))
                if card["stage_status"] == "queued" and str(card["current_task_id"]).startswith(DIRECT_EXEC_PREFIX):
                    with wb_connect() as c:
                        row = c.execute("SELECT dispatch FROM flow_attempts WHERE board_slug=? AND native_task_id=?",
                                        (slug, card["current_task_id"])).fetchone()
                    enqueue_stage(slug, root_id, card["stage"], card["round"], card["current_task_id"], json.loads(row[0]))
                flow_event(slug, root_id, card["stage"], "resumed", "人工恢复流程")
                if card["stage_status"] in ("queued", "running") and not str(card["current_task_id"]).startswith(DIRECT_EXEC_PREFIX):
                    maybe_dispatch(slug, 2, "flow-resume")
                self.json({"ok": True, "paused": False})
                return
            if action == "ask":
                if str(card["current_task_id"]).startswith(DIRECT_EXEC_PREFIX) and card["stage_status"] in ("queued","running"):
                    cancel_stage(slug, card, "人工提问，停止本轮")
                q = str(data.get("question") or "").strip() or "请人工确认当前阶段是否继续或调整方向"
                st = "waiting_input" if card["stage_status"] in ("queued", "running", "blocked") else card["stage_status"]
                with wb_connect() as c:
                    c.execute("UPDATE flow_cards SET stage_status=?,waiting_question=?,updated_at=? "
                              "WHERE board_slug=? AND root_task_id=?",
                              (st, q[:1500], now, slug, root_id))
                flow_event(slug, root_id, card["stage"], "question", q)
                self.json({"ok": True, "waiting_question": q})
                return
            if action == "answer":
                ans = str(data.get("answer") or "").strip()
                if not ans:
                    raise ValueError("请填写回复内容")
                if card["stage_status"] not in ("waiting_input", "blocked"):
                    raise ValueError("当前没有待回复的问题或阻塞")
                stage_id = card["stage"] if card["stage"] in STAGE_IDS else "plan"
                new_round = int(card["round"]) + 1
                round_guard(card, new_round, bool(data.get("force")))
                nid = create_stage_task(slug, dict(card), stage_id, new_round, extra="人工回复：" + ans)
                flow_event(slug, root_id, stage_id, "answered", f"人工回复：{ans[:600]}")
                if not nid.startswith(DIRECT_EXEC_PREFIX): maybe_dispatch(slug, 2, "flow-answer")
                self.json({"ok": True, "stage": stage_id, "round": new_round, "native_task_id": nid})
                return
            if action == "switch_model":
                stage_id = card["stage"]
                if stage_id not in STAGE_IDS:
                    raise ValueError("仅四环节中的卡可以切换模型")
                bound = stage_runtime(stage_id, slug)
                role = str(bound.get("role") or bound_role_for_stage(stage_id, slug))
                if not bound:
                    raise ValueError("本机执行通道未启用或未绑定到四环节，模型由 Hermes Profile 决定，请在「Agent 与阶段」中修改 Agent 模型")
                if not AI_TEAM_SWITCHABLE.get(role):
                    raise ValueError("该成员模型由 Hermes ai-team skill 的 team.py 常量锁定并带前置校验，工作台不代改 skill；请在「Agent 与阶段」查看锁定说明")
                options = role_model_options(role)
                model = str(data.get("model") or "").strip()
                if model not in options or len(options) < 2:
                    raise ValueError("只能切换到「Agent 与阶段 → 成员模型方案」里已登记的备用模型：" + "、".join(options[1:]))
                if card["stage_status"] not in ("blocked", "waiting_input") and not card["paused"] \
                        and not data.get("force"):
                    raise ValueError("当前阶段仍在执行中；请等它阻塞后切换，或明确确认强制切换")
                new_round = int(card["round"]) + 1
                round_guard(card, new_round, bool(data.get("force")))
                reason = str(data.get("reason") or "").strip() or "人工切换成员模型"
                used = ""
                last = next((a for a in reversed(flow_info(slug, root_id)["attempts"])
                             if a["stage"] == stage_id), None)
                if last:
                    used = str(last.get("model") or "")
                if str(card["current_task_id"]).startswith(DIRECT_EXEC_PREFIX) and card["stage_status"] in ("queued","running"):
                    cancel_stage(slug, card, "人工更换模型")
                    with wb_connect() as c:
                        card,_ = dag.load(c,slug,root_id)
                extra = (f"人工切换本阶段模型为 {model}" + (f"（上轮 {used}）" if used else "")
                         + f"。原因：{reason}。上游已通过的交付物仍有效，请按本阶段职责继续执行。")
                nid = create_stage_task(slug, dict(card), stage_id, new_round,
                                       extra=extra, model_override=model)
                flow_event(slug, root_id, stage_id, "model_switched",
                           f"成员模型 {used or options[0]} → {model}（第 {new_round} 轮）: {reason[:400]}")
                if not nid.startswith(DIRECT_EXEC_PREFIX): maybe_dispatch(slug, 2, "flow-switch-model")
                self.json({"ok": True, "stage": stage_id, "round": new_round,
                           "model": model, "native_task_id": nid})
                return
            if action in ("approve", "return", "retry"):
                if action == "approve":
                    if card["stage"] != "human":
                        raise ValueError("仅「人工验收」阶段可通过")
                    quality.verify_files(sys.modules[__name__],slug,root_id)
                    with wb_connect() as c:
                        c.execute("UPDATE flow_cards SET stage='done',stage_status='done',"
                                  "blocked_reason='',waiting_question='',updated_at=? "
                                  "WHERE board_slug=? AND root_task_id=?",
                                  (now, slug, root_id))
                    flow_event(slug, root_id, "done", "human_approved", "人工验收通过，任务完成")
                    self.json({"ok": True, "stage": "done"})
                    return
                new_round = int(card["round"]) + 1
                round_guard(card, new_round, bool(data.get("force")))
                if action == "return":
                    to_stage = str(data.get("to_stage") or "plan").strip()
                    if card["stage"] in STAGE_IDS and to_stage in STAGE_IDS and STAGE_IDS.index(to_stage) >= STAGE_IDS.index(card["stage"]):
                        raise ValueError("只能退回更早的阶段")
                    if to_stage not in STAGE_IDS:
                        raise ValueError("退回目标阶段不合法")
                    reason = str(data.get("reason") or "").strip() or "人工验收退回"
                    nid = create_stage_task(slug, dict(card), to_stage, new_round, extra=reason)
                    flow_event(slug, root_id, to_stage, "returned",
                               f"人工退回至「{STAGE_BY_ID[to_stage]['name']}」(第 {new_round} 轮): {reason[:300]}")
                    if not nid.startswith(DIRECT_EXEC_PREFIX): maybe_dispatch(slug, 2, "flow-return")
                    self.json({"ok": True, "stage": to_stage, "round": new_round, "native_task_id": nid})
                    return
                if action == "retry":
                    stage_id = card["stage"] if card["stage"] in STAGE_IDS else "plan"
                    if stage_id == "verify":
                        why = verify_preflight(slug, root_id, dict(card))
                        if why:
                            raise ValueError(why)
                    nid = create_stage_task(slug, dict(card), stage_id, new_round,
                                            extra=card["blocked_reason"] or "重试当前阶段")
                    flow_event(slug, root_id, stage_id, "retried", f"第 {new_round} 轮重试")
                    if not nid.startswith(DIRECT_EXEC_PREFIX): maybe_dispatch(slug, 2, "flow-retry")
                    self.json({"ok": True, "stage": stage_id, "round": new_round, "native_task_id": nid})
                    return
        if len(parts) == 4 and parts[3] == "agents":
            default_a = str(data.get("default_agent") or "").strip()
            valid = {a["name"] for a in list_agents(force=True)}
            if default_a and default_a not in valid:
                raise ValueError("未知 Agent: " + default_a)
            stages = data.get("stage_agents") or {}
            if not isinstance(stages, dict):
                raise ValueError("阶段配置格式不合法")
            clean = {}
            for k, v in stages.items():
                v = str(v or "").strip()
                if v:
                    if v not in valid:
                        raise ValueError("未知 Agent: " + v)
                    clean[k] = v
            with wb_connect() as c:
                c.execute(
                    "INSERT INTO project_agents(board_slug,default_agent,stage_agents,updated_at) "
                    "VALUES(?,?,?,?) ON CONFLICT(board_slug) DO UPDATE SET "
                    "default_agent=excluded.default_agent,stage_agents=excluded.stage_agents,"
                    "updated_at=excluded.updated_at",
                    (slug, default_a, json.dumps(clean, ensure_ascii=False), int(time.time())),
                )
            self.json({"ok": True, "project_agents": project_agents(slug)})
            return
        if len(parts) == 5 and parts[3] == "skills" and parts[4] == "trust":
            workdir = project_workdir(slug)
            if not workdir:
                raise ValueError("请先为项目绑定本地文件夹")
            code, out = run_hermes(["skills", "trust", workdir], timeout=60)
            if code != 0:
                raise ValueError(out or "信任项目技能失败")
            self.json({"ok": True, "output": out[:400], "skills": project_local_skills(slug)})
            return
        if len(parts) == 4 and parts[3] == "issues":
            title = str(data.get("title") or "").strip()
            if not title:
                raise ValueError("标题不能为空")
            body = str(data.get("body") or "")
            module = str(data.get("module") or infer_module(title))
            priority = str(data.get("priority_label") or "中")
            # 待定阶段只写工作台库，绝不创建原生 triage（避免被 Hermes 自动拆解）
            task_id, meta = create_business_card(slug, title, body, module, priority)
            flow_event(slug, task_id, "draft", "created", "一句话建卡，仅保存未调用模型")
            start_error=""
            if data.get("auto_start"):
                try:
                    start_flow(slug, task_id, auto_dispatch=True)
                except (ValueError,OSError) as exc:
                    start_error=ops.clean(exc)
                    flow_event(slug,task_id,"draft","start_failed",start_error)
            self.json({"ok": True, "task_id": task_id, "meta": meta,"start_error":start_error}, 201)
            return
        if len(parts) == 4 and parts[3] == "dispatch":
            maybe_dispatch(slug, int(data.get("max") or 4), "manual")
            msg = ("Gateway 在线，由内嵌派发器统一领取执行（约 60 秒一次 tick）"
                   if gateway_status()["webapp_ok"] else "Gateway 离线，已触发 CLI 派发")
            self.json({"ok": True, "message": msg})
            return
        if len(parts) == 4 and parts[3] == "open-folder":
            wd = str(data.get("path") or project_workdir(slug))
            if not wd:
                raise ValueError("该项目未绑定本地文件夹")
            p = Path(os.path.normpath(wd))
            if not p.is_dir():
                raise FileNotFoundError("文件夹不存在: " + str(p))
            os.startfile(str(p))  # type: ignore[attr-defined]
            self.json({"ok": True, "path": str(p)})
            return
        if len(parts) == 6 and parts[3] == "issues" and parts[5] == "comment":
            task_id = parts[4]
            body = str(data.get("body") or "").strip()
            if not body:
                raise ValueError("评论不能为空")
            native = False
            out = ""
            if task_id.startswith("wb_"):
                with wb_connect() as c:
                    if not c.execute("SELECT 1 FROM flow_cards WHERE board_slug=? AND root_task_id=?",
                                     (slug, task_id)).fetchone():
                        raise FileNotFoundError("业务卡不存在")
            else:
                with kanban_connect(slug) as c:
                    if not c.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
                        raise FileNotFoundError("任务不存在")
                code, out = run_hermes(["kanban", "--board", slug, "comment", task_id, body], timeout=60)
                native = code == 0
            if not native:
                with wb_connect() as c:
                    c.execute(
                        "CREATE TABLE IF NOT EXISTS local_comments(board_slug TEXT,task_id TEXT,author TEXT,body TEXT,created_at INTEGER)"
                    )
                    c.execute("INSERT INTO local_comments VALUES(?,?,?,?,?)",
                              (slug, task_id, "user", body, int(time.time())))
            self.json({"ok": True, "native": native, "output": out[:300]})
            return
        if len(parts) == 6 and parts[3] == "issues" and parts[5] == "status":
            task_id = parts[4]
            target = str(data.get("status") or "")
            actions = {
                "ready": ["promote"], "blocked": ["block"],
                "archived": ["archive"], "review": ["request-review"],
                "unblock": ["unblock"],
            }
            if target not in actions:
                raise ValueError("不支持的目标状态")
            code, out = run_hermes(
                ["kanban", "--board", slug] + actions[target] + [task_id], timeout=60
            )
            if code != 0:
                raise ValueError(out or "状态变更失败")
            self.json({"ok": True, "output": out[:300]})
            return
        self.error(404, "未知接口")

    # --- PATCH /api ---
    def api_patch(self, path: str, data: dict[str, Any],
                  query: dict[str, list[str]] | None = None) -> None:
        parts = [p for p in path.split("/") if p]
        if parts == ["api", "stage-agents"]:
            reg = load_registry()
            valid = {a["id"] for a in reg["agents"]}
            stages = data.get("stage_agents") or {}
            if not isinstance(stages, dict):
                raise ValueError("stage_agents 必须是对象")
            board = str((query or {}).get("board", [""])[0]).strip()
            if board:
                if data.get("reset"):
                    with wb_connect() as c:
                        c.execute("UPDATE project_agents SET team_stage_agents='{}',updated_at=? "
                                  "WHERE board_slug=?", (int(time.time()), board))
                    self.json({"ok": True, "stage_agents": stage_agents_for(board),
                               "scope": "inherited", "board": board,
                               "default_stage_agents": reg["stage_agents"]})
                    return
                # 项目级：只写当前项目的四环节分配，其他项目与工程级默认都不变
                effective = save_project_stage_agents(board, stages)
                self.json({"ok": True, "stage_agents": effective, "scope": "project",
                           "board": board, "default_stage_agents": reg["stage_agents"]})
                return
            for k, v in stages.items():
                if k not in STAGE_IDS:
                    raise ValueError("未知阶段: " + k)
                v = str(v or "").strip()
                if v and v not in valid:
                    raise ValueError("未知 Agent: " + v)
                reg["stage_agents"][k] = v
            save_registry(reg)
            self.json({"ok": True, "stage_agents": reg["stage_agents"], "scope": "default",
                       "note": "仅作为未单独配置的新项目默认分配，不影响已有项目的项目级设置"})
            return
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "agents":
            name = parts[2]
            reg = load_registry()
            entry = next((a for a in reg["agents"] if a.get("id") == name), None)
            if not entry:
                raise FileNotFoundError("Agent 不存在: " + name)
            if "display_name" in data:
                entry["display_name"] = str(data["display_name"] or name).strip()
            if "role" in data:
                entry["role"] = str(data["role"] or "").strip()
                hp = entry.get("hermes_profile") or name
                role = entry["role"]
                if role:
                    code, out = run_hermes(["profile", "describe", hp, "--text", role], timeout=60)
                    if code != 0:
                        raise ValueError(out or "写入 Hermes Profile 角色说明失败")
                else:
                    meta_file = (HERMES_HOME / "profile.yaml" if hp == "default"
                                 else HERMES_HOME / "profiles" / hp / "profile.yaml")
                    if meta_file.is_file():
                        lines = [ln for ln in meta_file.read_text(encoding="utf-8").splitlines()
                                 if not re.match(r"^\s*description(_auto)?\s*:", ln)]
                        ops.atomic(meta_file, "\n".join(lines).rstrip() + "\n", encoding="utf-8")
            if "model" in data or "provider" in data:
                prov, model = split_model(
                    str(data.get("model") if "model" in data else entry.get("model") or ""),
                    str(data.get("provider") if "provider" in data else entry.get("provider") or ""))
                entry["model"], entry["provider"] = model, prov
            if "hermes_profile" in data:
                hp = str(data["hermes_profile"] or name).strip()
                if not re.fullmatch(r"[a-z0-9_-]{1,64}", hp):
                    raise ValueError("Hermes Profile 名称不合法")
                entry["hermes_profile"] = hp
            if "enabled" in data:
                entry["enabled"] = bool(data["enabled"])
            entry["updated_at"] = int(time.time())
            save_registry(reg)
            clear_agent_cache()
            self.json({"ok": True, "agent": entry})
            return
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "boards" and parts[3] == "workdir":
            slug = parts[2]
            board_dir(slug)
            with wb_connect() as c:
                if c.execute("""SELECT 1 FROM flow_cards WHERE board_slug=? AND stage NOT IN ('draft','done')
                              UNION ALL SELECT 1 FROM native_pending WHERE slug=?""",(slug,slug)).fetchone():
                    raise ValueError("项目仍有待交接、验收或在途任务，不能更换工作目录")
            wd = normalize_workdir(str(data.get("workdir") or ""), create=bool(data.get("create_folder")))
            code, out = run_hermes(
                ["kanban", "boards", "set-default-workdir", slug] + ([wd] if wd else []), timeout=60
            )
            if code != 0:
                raise ValueError(out or "设置工作目录失败")
            with wb_connect() as c:
                c.execute("UPDATE project_meta SET workdir=? WHERE board_slug=?", (wd, slug))
            self.json({"ok": True, "workdir": wd, "output": out[:300]})
            return
        if len(parts) != 6 or parts[0] != "api" or parts[1] != "boards" or parts[3] != "issues" or parts[5] != "meta":
            self.error(404, "未知接口")
            return
        slug, task_id = parts[2], parts[4]
        board_dir(slug)
        ensure_issue_meta(slug, task_id)
        fields = []
        values = []
        for k in ("module", "priority_label"):
            if k in data:
                fields.append(f"{k}=?")
                values.append(str(data[k]))
        if not fields:
            raise ValueError("没有可更新字段")
        values += [slug, task_id]
        with wb_connect() as c:
            if c.execute("SELECT 1 FROM native_pending WHERE slug=? AND rid=?",(slug,task_id)).fetchone():
                raise ValueError("原生交接待核对，请先重启")
            if "module" in data and c.execute("SELECT 1 FROM flow_cards WHERE board_slug=? AND root_task_id=? AND stage!='draft' AND module!=?",(slug,task_id,str(data["module"]))).fetchone():
                raise ValueError("已启动的卡片归档目录固定，不能移动模块")
            c.execute(f"UPDATE flow_cards SET {','.join(fields)} WHERE board_slug=? AND root_task_id=?", values)
            c.execute(f"UPDATE issue_meta SET {','.join(fields)} WHERE board_slug=? AND task_id=?", values)
            row = c.execute("SELECT * FROM issue_meta WHERE board_slug=? AND task_id=?", (slug, task_id)).fetchone()
        self.json({"ok": True, "meta": dict(row)})


def main() -> None:
    _lease = ops.exclusive(WB_DB)
    ops.check_previous_pid(DATA_DIR/"server.pid")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    init_wb_db()
    apply_flow_templates()
    recover_interrupted()
    native_dispatch.recover(sys.modules[__name__])
    dag.recover(sys.modules[__name__])
    threading.Thread(target=flow_engine_loop, daemon=True, name="flow-engine").start()
    ops.atomic(DATA_DIR / "server.pid",str(os.getpid()))

    # 本机 Agent/技能/MCP 扫描很慢，放到后台预热，服务本身立刻可访问
    def warmup() -> None:
        scan_cache_read()
        load_registry()
        refresh_scan_async()

    threading.Thread(target=warmup, daemon=True, name="scan-warmup").start()
    print(f"{APP_NAME}（四环节游戏流程）已启动: http://{HOST}:{PORT}")
    print(f"HERMES_HOME = {HERMES_HOME}")
    print(f"Agent 配置  = {AGENTS_JSON}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        server.server_close()
        (DATA_DIR/"server.pid").unlink(missing_ok=True)


if __name__ == "__main__":
    main()
