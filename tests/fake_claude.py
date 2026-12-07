"""测试用的假 claude（Claude Code -p --output-format json）。prompt 走 stdin。

prompt 含 BUGGY 时返回 fail，否则 pass；输出格式与真实 CLI 的单个 result 对象一致。
"""
import json
import sys

prompt = sys.stdin.read()
fail = "BUGGY" in prompt
verdict = {"verdict": "pass" if not fail else "fail", "summary": "检查完毕",
           "issues": [{"severity": "high", "file": "a.py", "line": 1, "problem": "有 bug", "evidence": "x"}] if fail else []}
text = "审查结果如下\n```json\n" + json.dumps(verdict, ensure_ascii=False) + "\n```"
print(json.dumps({"type": "result", "is_error": False, "result": text, "session_id": "c1",
                  "total_cost_usd": 0.01, "modelUsage": {"qwen3.7-plus": {}}}))
