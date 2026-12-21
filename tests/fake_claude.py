"""测试用的假 claude（Claude Code -p --output-format json）。prompt 走 stdin。

- prompt（diff）里含 BUGGY 时返回 fail（一个 high、agent 可修的问题）；含 HUMANQ 时额外带一个 needs_human 问题；
  否则 pass。真实 CLI 的输出格式是单个 result 对象。
"""
import json
import sys


def acceptance_block(prompt):
    """主控提示里有冻结清单时，像真实主控那样逐项输出 hub_acceptance（双阶段监工也会带上计划清单）。"""
    if "hub_acceptance" not in prompt or "验收清单（第" not in prompt:
        return ""
    lines = prompt.rsplit("验收清单（第", 1)[1].splitlines()[1:]
    ids = []
    for line in lines:
        if not line.startswith("- "):
            break
        ids.append(line[2:].split("：", 1)[0])
    rows = [{"id": i, "passed": True, "evidence": "fake: 本轮已检查"} for i in ids]
    return "\n```hub_acceptance\n" + json.dumps({"items": rows}, ensure_ascii=False) + "\n```"

prompt = sys.stdin.read()
if "Agent Hub 规划者" in prompt:  # 只读规划者：输出执行计划
    assert "Write" not in sys.argv and "Edit" not in sys.argv and "Bash" not in sys.argv
    plan = {"summary": "百炼规划", "steps": [{"id": "S1", "title": "实现", "acceptance": "pytest -q"}]}
    text = "```json\n" + json.dumps(plan, ensure_ascii=False) + "\n```"
    print(json.dumps({"type": "result", "is_error": False, "result": text,
                      "session_id": "01234567-1234-1234-1234-0123456789ab", "modelUsage": {"qwen4-max": {}}}))
    sys.exit(0)
if acceptance_block(prompt):  # 百炼主控：按清单逐项取证
    print(json.dumps({"type": "result", "is_error": False, "result": "## 结论\n完成" + acceptance_block(prompt),
                      "session_id": "01234567-1234-1234-1234-0123456789ab", "modelUsage": {"qwen4-max": {}}}))
    sys.exit(0)
changes = prompt.split("## 新增的未跟踪文件", 1)[-1]  # 只看改动，不看“原始任务”
untracked = [ln[2:].strip() for ln in changes.split("## diff", 1)[0].splitlines() if ln.startswith("- ")]
import os  # noqa: E402
for f in untracked:  # 真实审查员会用 Read 看新文件
    target = os.path.join(prompt.split("## 目标目录\n", 1)[1].split("\n", 1)[0].strip(), f)
    if os.path.exists(target):
        changes += open(target).read()
issues = []
if "BUGGY" in changes:
    issues.append({"severity": "high", "file": "a.py", "line": 1, "problem": "有 bug", "evidence": "x", "needs_human": False})
if "HUMANQ" in changes:
    issues.append({"severity": "medium", "file": "a.py", "line": 2, "problem": "要用哪种方案需要用户定",
                   "evidence": "审查环境无法运行测试，需求未说明", "needs_human": True})
verdict = {"verdict": "fail" if issues else "pass", "summary": "检查完毕", "issues": issues}
text = "审查结果如下\n```json\n" + json.dumps(verdict, ensure_ascii=False) + "\n```"
print(json.dumps({"type": "result", "is_error": False, "result": text, "session_id": "01234567-1234-1234-1234-0123456789ab",
                  "total_cost_usd": 0.01, "modelUsage": {"qwen4-max": {}}}))
