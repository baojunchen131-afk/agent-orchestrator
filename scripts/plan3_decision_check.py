"""Plan3 A6：待办降噪指标。在临时 Hub 中按三个阶段重放脱敏的目录归档案例，统计待办卡数量。

用法：
  .venv/bin/python scripts/plan3_decision_check.py                    # 当前代码
  .venv/bin/python scripts/plan3_decision_check.py --baseline <旧版本仓库路径>   # 同时统计旧版本（只读加载）
阶段：第 1 轮（首次审批）、第 1–2 轮（答复前）、第 1–3 轮加最终决策记录（配置未生效）。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "tests" / "fixtures" / "plan3_archive_case"
STAGES = [("第 1 轮", 1, False), ("第 1–2 轮", 2, False), ("第 1–3 轮 + 已答复记录", 3, True)]
EXPECT = {"第 1 轮": 1, "第 1–2 轮": 1, "第 1–3 轮 + 已答复记录": 1}
COUNT = ("import sys; sys.path.insert(0, sys.argv[1]); from agent_hub import config, intervention; "
         "items = intervention.inbox(config.load_settings()); "
         "import json; print(json.dumps([[i['level'], i.get('blocker'), i['question'][:30]] for i in items], ensure_ascii=False))")


def stage_home(n, with_store):
    home = Path(tempfile.mkdtemp(prefix="plan3-decision-"))
    (home / "tasks").mkdir()
    for tid in sorted(os.listdir(CASE / "tasks"))[:n]:
        shutil.copytree(CASE / "tasks" / tid, home / "tasks" / tid)
    if with_store:
        shutil.copytree(CASE / "decisions", home / "decisions")
    return home


def count(repo, home):
    env = {k: v for k, v in os.environ.items() if k != "AGENT_HUB_PARENT_TASK"}
    env.update(AGENT_HUB_HOME=str(home), AGENT_HUB_ENV_FILE="/nonexistent", PYTHONPATH=str(repo))
    out = subprocess.run([sys.executable, "-c", COUNT, str(repo)], env=env, capture_output=True, text=True, timeout=60, cwd=repo)
    if out.returncode:
        raise SystemExit(out.stderr[-800:])
    return json.loads(out.stdout.strip().splitlines()[-1])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    ok = True
    for name, n, store in STAGES:
        home = stage_home(n, store)
        now = count(ROOT, home)
        line = f"{name}：当前 {len(now)} 张 {[c[1] for c in now]}"
        if args.baseline:
            line += f"；旧版本 {len(count(args.baseline.resolve(), home))} 张"
        ok &= len(now) == EXPECT[name]
        print(("PASS " if len(now) == EXPECT[name] else "FAIL ") + line)
        shutil.rmtree(home)
    print("RESULT", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
