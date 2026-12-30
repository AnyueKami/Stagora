from typing import Any
import re

# ③/④ 报告结论判定：只认「结论标识行」，避免正文里的 FAIL/不通过/额度/余额不足等词被误判。
# 这类误判在真实任务里出现过多次：长报告既会引用上游问题，也会把测试用例写进正文。
VERDICT_LINE_RE = re.compile(r"结论|综合验收|验收判定|最终判定|最终处理建议|放行|verdict|decision|lgtm", re.I)
REJECT_RE = re.compile(
    r"needs[_ -]?changes|request[_ ]?changes|changes requested|reject(?:ed)?|\bFAIL\b|"
    r"不通过|未通过|不予(?:验收)?放行|不放行|退回(?:实施|策划|重做|修复|阶段)",
    re.I,
)
PASS_RE = re.compile(r"\b(?:PASS|approved|lgtm)\b|(?:^|[^不未])通过(?!\s*条件)", re.I)
VERDICT_REPORT_RE = re.compile(r"^[\w.\-]+\.(?:md|txt|markdown)$", re.I)
# 评审/验收报告结论下方的三行汇总（工作台读取，决定是否阻塞自动退回）
SUMMARY_ITEM_RE = re.compile(r"^[\-\*•]?\s*(?P<key>[^:：\n]{2,36}?)\s*[:：]\s*(?P<n>\d+)\s*(?:条|项|个)?\s*$")
BLOCKING_KEY_RE = re.compile(r"阻塞|blocking", re.I)
HUMAN_KEY_RE = re.compile(r"人工|待确认|确认项|human", re.I)
SUGGEST_KEY_RE = re.compile(r"非阻塞|不阻塞|建议|范围外|后续|suggest|out[_ ]of[_ ]scope", re.I)


def parse_report_summary(text: str) -> dict[str, Any]:
    """解析评审报告结论下的三行汇总：阻塞项 / 待人工确认 / 建议·范围外。

    未写汇总行时返回 found=False，调用方按旧行为（任何不通过都算阻塞）处理。
    """
    out: dict[str, Any] = {"summary_found": False, "blocking": None, "human": None, "suggest": None}
    for raw in (text or "").splitlines():
        line = raw.strip().replace("**", "").replace("`", "")
        if not line or len(line) > 120:
            continue
        key, n = "", None
        m = SUMMARY_ITEM_RE.match(line)
        if m:
            key, n = m.group("key").strip(), int(m.group("n"))
        else:
            # 兼容表格写法：| 阻塞项 | 1 |
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) == 2 and re.fullmatch(r"\d+\s*(?:条|项|个)?", cells[1]):
                key, n = cells[0], int(re.match(r"\d+", cells[1]).group(0))
        if n is None:
            continue
        if SUGGEST_KEY_RE.search(key):
            out["suggest"] = n if out["suggest"] is None else max(out["suggest"], n)
        elif BLOCKING_KEY_RE.search(key):
            out["blocking"] = n if out["blocking"] is None else max(out["blocking"], n)
        elif HUMAN_KEY_RE.search(key):
            out["human"] = n if out["human"] is None else max(out["human"], n)
        else:
            continue
        out["summary_found"] = True
    return out


def verdict_from_report(text: str) -> dict[str, Any]:
    """从报告正文中提取本轮明确结论（reject / pass / unknown）、判定依据行与三行汇总。"""
    reject_lines: list[str] = []
    pass_lines: list[str] = []
    for raw in (text or "").splitlines()[:4000]:
        line = raw.strip()
        if not line or len(line) > 300 or not VERDICT_LINE_RE.search(line):
            continue
        # 形如 `| plan.md | ... |` 的表格行是在引用上游产物，不是本轮结论
        cells = [x.strip().replace("**", "").replace("`", "") for x in line.strip().strip("|").split("|")]
        if cells and VERDICT_REPORT_RE.fullmatch(cells[0]):
            continue
        norm = line.replace("**", "").replace("`", "").replace("|", " ").strip()
        if re.search(r"(?i)not\s+(?:pass|approved)|不能通过|不可通过|无法通过|不予通过|暂缓通过|未能通过",norm):
            return {"verdict":"unknown","evidence":[norm[:220]],"reason":"结论含否定或暂缓表述",**parse_report_summary(text)}
        if REJECT_RE.search(norm):
            reject_lines.append(norm[:220])
        if PASS_RE.search(norm):
            pass_lines.append(norm[:220])
    summary = parse_report_summary(text)
    if reject_lines:
        return {"verdict": "reject", "evidence": reject_lines[:3], "pass_lines": pass_lines[:2], **summary}
    if pass_lines:
        return {"verdict": "pass", "evidence": pass_lines[:3], "pass_lines": pass_lines[:2], **summary}
    return {"verdict": "unknown", "evidence": [], "pass_lines": [], **summary}
