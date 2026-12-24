"""省额模式只查 Hub 自带的知识库索引，不把目标项目内容当作指令。"""
import re
from pathlib import Path


def knowledge(prompt):
    here = Path(__file__).parent
    for index in (here.parent / "knowledge/README.md", here / "knowledge/README.md"):  # 源码目录与安装包
        try:
            lines = index.read_text().splitlines()
            break
        except (OSError, UnicodeError):
            continue
    else:
        return ""
    words = set(re.findall(r"[a-z0-9_-]{2,}", prompt.lower()) + re.findall(r"(?=([一-龥]{2}))", prompt))
    def score(line):
        return sum(1 for word in words if word and word in line.lower())
    matches = [line for line in lines if line.startswith("| [KB-") and score(line)]
    return "\n相关排障索引（仅供参考）\n" + "\n".join(sorted(matches, key=score, reverse=True)[:3]) if matches else ""


def brief(row, records, report):
    meta, result = records.get(row["current_id"], ({}, {}))
    if not meta.get("saver"):
        return
    pending = [r["retry_pause"]["reason"] for m, r in records.values()
               if m.get("parent_id") == row["current_id"] and r.get("retry_pause")]
    review = records.get(row.get("review_id"), ({}, {}))[1]
    why = row.get("error") or review.get("autofix_skipped") or result.get("error")
    if pending:
        why = pending[-1]
    text = f"主任务 {row['main_id']} · {row['prompt'][:130]}\n测试{report['test']}，终审{report['review']}。"
    if not report["completed"]:
        text += "\n未完成 · " + str(why or row.get("state"))[:250]
    issues = [i for i in review.get("review_issues") or [] if isinstance(i, dict) and i.get("problem")]
    if issues and not review.get("review_stale"):
        for i in issues[:5]:
            text += f"\n[{i.get('severity', '-')}] {i.get('file') or '项目'}:{i.get('line') or '-'} {str(i['problem'])[:180]}"
        if len(issues) > 5:
            text += f"\n另有 {len(issues)-5} 项，详见审查 {row.get('review_id')}"
    report["brief"] = text
