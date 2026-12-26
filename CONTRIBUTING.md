# 参与改进：什么该进仓库，什么不该

本仓库**只提供工具本身**。每个人拉下来后，自己配置自己的 Agent、建自己的项目、跑自己的看板；这些个人配置与数据**永远不应该出现在仓库里**。

## 三层归属

| 层 | 内容 | 在哪里 | 是否入 Git |
|---|---|---|---|
| **工具代码**（可优化、可回馈） | `server.py`、`ai_team_runner.py`、`web/*`、`tests/*`、`*.bat`、`README.md`、`CONTRIBUTING.md`、`docs/使用指南.md`、`.github/` | 仓库 | ✅ 提 PR |
| **本机配置**（每人一份） | `data/agents.json`、`data/ai-team.json`、`data/modules.json`、`data/flow-policy.json`、`data/flow-templates.json` | 仓库 `data/`，已被 `.gitignore` 全部忽略 | ❌ 不提交 |
| **本机数据**（每人一份） | `data/workbench.db`（项目/范围/卡片/事件）、`%LOCALAPPDATA%\hermes\kanban\boards`（Hermes 原生看板、附件、运行记录） | 本机 | ❌ 不提交 |

配置文件由 `setup.bat` 从 `data/*.example.json` 生成；`flow-templates.json` 由网站「流程设置」页保存后生成。示例文件入仓库，实际配置不入仓库。

**改配置请走网站界面**：「Agent 与阶段」配自己的 Agent 与模型、「项目概览」建项目并设修改范围、「流程设置」调策略与四环节模板、「模块」增删泳道。这些改动即时生效，只影响你自己的机器，不需要也不应该提交。

## 发现工具本身不好用？两种回馈方式

**① 直接改代码提 PR**（推荐）

1. 确认问题是工具代码导致的，不是自己本机 Hermes / CLI / 配置没装好。
2. 建分支改 `server.py` / `ai_team_runner.py` / `web/*` / `tests/*`。
3. 服务在线时跑 `python tests/phase2b_smoke.py`，全部通过后提交。
4. `git status --short` 里**只应出现你主动改的代码文件**；如果出现 `data/*.json`、`*.db`、`logs/`、`*.png`，说明 `.gitignore` 被绕过或配置被误加，先停下来检查。
5. PR 描述写清：改了哪个环节、复现步骤、自检结果、是否影响已有数据格式。

**② 提 issue**（暂时没空改代码）

GitHub 上选 **「工具问题反馈」** 模板（`.github/ISSUE_TEMPLATE/bug_report.md`），按栏目带上：界面位置（哪个页/哪个按钮）、复现步骤、期望与实际行为、Python 与 Hermes 版本、Windows 版本、相关截图（截图放附件，别提交进仓库）。纯本机配置 / CLI 没装好的问题，先对照 `docs/使用指南.md` §2 与 §7，不必提 issue。

## 约定

- Python 只用标准库，前端为原生 HTML/CSS/JS，无构建步骤、无新增依赖。
- 源码 UTF-8，注释与界面文案中文；`.bat` 保持 CRLF。
- 默认值写在 `server.py` 的常量里（如 `STAGE_DEFS`、`DEFAULT_FLOW_POLICY`），**不要把任何具体项目名、个人目录、个人 Agent 名硬编码进源码**——那是使用者的本机数据。
- `docs/阶段*-验收*` 是本机验证记录，仅作参考；其中的本机绝对路径、用户名与带版本号的 WindowsApps 包名已做脱敏占位，工具行为以源码和 `README.md` 为准。
