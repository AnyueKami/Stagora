"""Small, evidence-only product checks. The existing workflow owns all gates."""

import json
from pathlib import Path
import re
import shutil
import tempfile

import managed_process as jobs
import operations as ops

ROLE = """你是独立功能验收员。先按用户原话判断要交付什么，再核对实现是否遗漏或做偏。上游结论是参考，不替代独立判断。
只用所给材料，不调用工具、不读取工程、不启动游戏、不重复工程检查、不改代码。区分平台实测、逻辑推演与未验证，实施自述不能作为实测证据。
仅有明确证据的范围内可修复重大偏差才退回，写出预期、实际和依据。业务歧义、证据不足、需实机的事项列待人工。
报告不超过 10 行。首行写 ## 结论：PASS 或 ## 结论：needs_changes，随后分三行写 阻塞项: 数字、待人工确认: 数字、建议/范围外: 数字。阻塞大于零必须用 needs_changes。
简述结果与证据，最后列人工实测清单（最多 3 条，操作→预期，无则写无）。"""


def focus(request):
    if re.search(
        "充值|首充|支付|交易|奖励|签到|元宝|金币|道具|领取|经济|余额|存档|删除", request
    ):
        return (
            "高风险：核对资格、数值、时间边界和状态变化，挑最相关的两项异常推演，如重复操作、断线或重登。",
            True,
        )
    if re.search("文案|文字|错别字|配置|数值", request):
        return "小改动：仅核对目标、修改前后内容及范围。", False
    return "核对主流程和一个关键异常。新玩法还需确认入口、完成条件与结果反馈。", False


def build(request, up, human, scope, extra, frozen, quality, review):
    instruction, risky = focus(request)
    sections = [ROLE, instruction]
    clipped = False

    def add(label, text, size):
        nonlocal clipped
        if not text:
            return
        text = ops.clean(text.strip())
        if len(text) > size:
            clipped = True
            text = text[:size] + "…[节选]"
        sections.append(label + "：" + text)

    add("原始需求", request, 1800)
    add("项目范围", scope, 350)
    if frozen:
        add(
            "决策与排除",
            frozen.get("answer", "") + " / " + frozen.get("excluded", ""),
            450,
        )
        add(
            "冻结项",
            "\n".join(
                x["id"] + " " + x["action"] + " → " + x["expected"]
                for x in frozen["items"]
            ),
            850,
        )
    if quality:
        add("必验编号", " ".join(quality["required"]), 250)
        add("补充意见", quality.get("note", ""), 220)
    for item in up:
        if item["stage"] == "review":
            continue
        with Path(item["path"]).open(encoding="utf8", errors="replace") as f:
            text = f.read(6000)
        if item["stage"].startswith("plan"):
            lines = [
                line
                for line in text.splitlines()
                if re.search(r"AC[-_ ]?\d+|验收标准|主流程", line, re.I)
            ]
            add("方案要点", "\n".join(lines) or text, 600)
        elif item["stage"] == "impl":
            add("实施摘要（自述）", text, 450)
    add(
        "③ 工程检查",
        "、".join(r["name"] + " " + r["status"] for r in review.get("rows", [])),
        320,
    )
    add("③ 移交人工确认", human or review.get("warning", ""), 320)
    add("返工重点", extra, 300)
    if clipped:
        sections.append("存在节选，不足以确认的条目必须转人工。")
    return "\n".join(sections), dict(
        clipped=clipped, risky=risky, manual=bool(human or review.get("manual"))
    )


def evidence_text(delta, rows, evidence, risky):
    # No second code review. Supply only selected business-related changed lines.
    lines = ["改动范围：" + ", ".join(delta.get("files", []))[:240]]
    if risky or evidence.get("focus", "").startswith("小改动"):
        relevant = [
            x[:130]
            for x in delta.get("diff", "").splitlines()
            if x.startswith(("+", "-"))
            and not x.startswith(("+++", "---"))
            and (
                not risky
                or re.search(r"\d|reward|claim|balance|login|reset|领取|奖励", x, re.I)
            )
        ]
        lines.append("关键变更节选：" + "\n".join(relevant)[:480])
    lines.append(
        "平台功能检查："
        + "\n".join(
            r["name"] + " " + r["status"] + " " + r.get("observed", "")[:130]
            for r in rows
        )[:580]
    )
    lines.append(
        "覆盖：" + json.dumps(evidence.get("coverage", {}), ensure_ascii=False)[:420]
    )
    if evidence.get("manual"):
        lines.append("待人工：" + evidence.get("warning", "缺少完整实测"))
    if (
        len(json.dumps(evidence.get("coverage", {}), ensure_ascii=False)) > 420
        or sum(
            len(r["name"]) + len(r["status"]) + len(r.get("observed", "")) + 3
            for r in rows
        )
        > 580
    ):
        evidence.update(manual=True, warning="实测摘要较长，请核对完整覆盖清单")
        lines.append(evidence["warning"])
    return "\n" + ops.clean("\n".join(lines))


def exact_text(request, delta):
    # Narrow grammar and one literal line in a single plain text file.
    match = re.fullmatch(
        r"(?:把|将)“([^“”\n]{1,60})”改为“([^“”\n]{1,60})”[。]?", request.strip()
    )
    files = delta.get("files", [])
    if (
        not match
        or len(files) != 1
        or not files[0].lower().endswith(".txt")
        or not delta.get("head")
    ):
        return False
    old, new = match.groups()
    if (
        old.startswith("-- ")
        or new.startswith("++ ")
        or old == new
        or max(map(len, (old, new))) > 40
    ):
        return False
    diff = delta.get("diff", "")
    hunks = list(re.finditer(r"(?m)^@@ .*?@@", diff))
    if len(hunks) != 1:
        return False
    changes = [
        line
        for line in diff[hunks[0].end() :].splitlines()[1:]
        if line.startswith(("+", "-"))
    ]
    return (
        len(diff) < 10000
        and diff.count("@@ ") <= 2
        and changes == ["-" + old, "+" + new]
    )


def run(nid, cmd, brief, out, timeout):
    # Give even CLIs without a read-only switch a separate, empty working directory.
    with tempfile.TemporaryDirectory(prefix="stagora-accept-") as tmp:
        root = Path(tmp).resolve()
        local = root / "input.md"
        result = root / out.name
        shutil.copyfile(brief, local)
        args = list(cmd)
        for key, value in (
            ("--brief", local),
            ("--project", root),
            ("--out", result),
            ("--sandbox", "read-only"),
        ):
            args[args.index(key) + 1] = str(value)
        proc = jobs.run(
            nid,
            "轻量功能验收",
            args,
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout + 120,
        )
        if not proc.returncode and result.is_file() and not result.is_symlink():
            shutil.copyfile(result, out)
        return proc


def totals(attempts):
    groups = {}
    for a in attempts:
        e = json.loads(a.get("checks") or "{}")
        group = groups.setdefault(
            a["stage"], dict(tokens=0, calls=0, unknown=0, measured=0, rounds=0)
        )
        group["rounds"] += 1
        calls = e.get("calls")
        if calls is None and not a["native_task_id"].startswith("local:"):
            calls = 1
        group["calls"] += calls or 0
        if type(e.get("tokens")) is int:
            group["tokens"] += e["tokens"]
            group["measured"] += 1
        elif calls or calls is None:
            group["unknown"] += 1
    return groups
