# Stagora · 序场

> 造词：**stage**（环节）+ **agora**（古希腊交接货物与消息的广场）。中文别称「序场」，Git 仓库名 `stagora`。

在本机 Hermes 之上做的一层「项目 / 看板 / 四环节流程」工作台：一句话建卡 → 四个环节由各自固定的本机 Agent 真实执行 → 交付物落到项目文件夹 → 人工验收通过或退回。

- 后端：`server.py`（Python 标准库，无第三方依赖）、`ai_team_runner.py`
- 前端：`web/`（原生 HTML / CSS / JS，无构建步骤）
- 默认地址：http://127.0.0.1:8765
- 当前版本：**阶段 2B 已完成并落档**；阶段 3（并行分支、依赖图、跨项目汇总等）暂缓，等实际使用中出现需求再开发

## ⚠️ 先读：这是一个单机本机工作台

**Git 只同步代码，不同步任何运行数据。** 看板、卡片、交付物、流程事件存在每台机器自己的两个位置：

| 数据 | 位置 |
|---|---|
| 工作台库（`workbench.db`）、本机配置 `data/*.json`（含 `flow-templates.json`） | 本仓库 `data/`，已全部被 `.gitignore` 忽略 |
| Hermes 原生看板 / 附件 / 任务运行记录 | `%LOCALAPPDATA%\hermes\kanban\boards\` |

服务固定监听 `127.0.0.1`（`HOST` 常量），且**没有任何鉴权**。所以：

- 多人协作 = 每人各自 clone 一份、各自本机跑一份、各自改代码后提 PR；**不是**大家连同一个网页共享同一份看板数据。
- 想变成团队共享服务，需要另做：监听地址与鉴权、数据库换成共享服务、Hermes 运行时集中化。这属于阶段 3 的架构改造，尚未实现。
- 界面里的「流程设置」「项目修改范围」「Agent 与阶段」「模块」都写进本机 `data/*.json`，**不会被提交，也不会与别人冲突**。改代码才走 Git。

## 本机运行前提

当前实现**绑定 Windows + 本机 Hermes 环境**，换个干净机器跑不起来。需要：

1. Windows + Python 3.13+（实测 3.13），`python` 在 PATH
2. 已安装 Hermes CLI（v1.0.8 实测），`hermes` 在 PATH，Gateway 处于运行状态
3. Hermes 的 `ai-team` skill 已安装，且四个环节对应的本机 CLI（Codex / Claude Code / OpenCode / WorkBuddy）按需可用
4. `%LOCALAPPDATA%\hermes` 下存在原生 kanban 目录结构

可选环境变量：`HERMES_HOME`（覆盖 Hermes 数据根目录，默认 `%LOCALAPPDATA%\hermes`）、`WB_PORT`（默认 8765）。

Linux / macOS 目前不支持：`.bat` 脚本、`taskkill`、`%LOCALAPPDATA%`、`WindowsApps` 路径探测都是 Windows 专属。

## 快速开始

```bat
git clone <仓库地址>
cd stagora
setup.bat          :: 把 data/*.example.json 复制成本机配置（已存在的不覆盖）
start.bat           :: 启动并自动打开浏览器
```

或手动初始化：

```powershell
Copy-Item data\*.example.json data\   # 再逐个改名为 *.json
python server.py
```

停止用 `stop.bat`，备份用 `backup.bat`（同时打包 `data/` 与 Hermes 看板/附件）。

自检（需服务在线、且本机至少建了一个项目）：`python tests/phase2b_smoke.py`，共 21 项，不绑定任何具体项目或具体配置。

## 目录说明

```
server.py              全部 API、数据库、流程引擎、任务单/提示词生成
ai_team_runner.py      本机 ai-team 执行通道
web/                   前端三件套
data/*.example.json    可入库的配置示例；data/*.json 为本机私有配置
start.bat / stop.bat / setup.bat / backup.bat
tests/phase2b_smoke.py 上线前必测
docs/                  设计方案 + 阶段 0/1/2A 验收指南 + 阶段 2B 落档报告
```

## 参与修改

**仓库 = 纯工具代码；配置和数据 = 各自本机。** 详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

- 改代码（工具本身的问题）：改 `server.py`、`ai_team_runner.py`、`web/*`、`tests/*`，跑 `python tests/phase2b_smoke.py` 后提 PR。
- 改本机行为（流程策略、四环节模板、模块、项目修改范围、Agent 绑定与模型）：直接在网站的「流程设置 / 项目概览 / Agent 与阶段」里改，写入 `data/*.json`，**不提交**。
- 源码里不允许硬编码任何具体项目名、个人目录、个人 Agent 名。
- 已知限制见 `docs/阶段2B-上线前必测与落档报告.md`：修改范围约束是提示词 + 审计级而非文件系统沙箱；Hermes 未上报 token 用量，界面不估算成本。

## 许可证

仓库暂未附 `LICENSE`。团队/公开协作前请先明确许可与归属，再补充该文件。
