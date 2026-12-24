"""Project policy and delivery state, separate from subprocess exit status."""
import json
from pathlib import Path


def policy(home: Path, project: Path):
    path = home / "projects.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    cfg = data.get(str(project), {}) if isinstance(data, dict) else None
    if not isinstance(cfg, dict) or set(cfg) - {"worktree", "tests", "build"}:
        raise ValueError("projects.json 项目配置无效")
    def valid(commands):
        return isinstance(commands, list) and all(
            isinstance(cmd, list) and cmd and all(isinstance(x, str) and x for x in cmd) for cmd in commands)

    if not isinstance(cfg.get("worktree", False), bool) or not valid(cfg.get("tests", [])):
        raise ValueError("worktree 应为布尔值，tests 应为非空命令参数数组的列表")
    if not valid(cfg.get("build", [])):
        raise ValueError("build 应为非空命令参数数组的列表")
    return cfg


def _acceptance_failed(result):
    acc = result.get("acceptance")
    if acc is None:
        return False
    items = acc.get("items") if isinstance(acc, dict) else None
    return not isinstance(items, list) or not all(isinstance(i, dict) and i.get("passed") is True
                                                  and str(i.get("evidence") or "").strip() for i in items)


DELIVERY_STATES = ("validating", "reviewing", "fixing", "needs_human", "unverified", "reviewed", "rejected", "passed")


def delivery(directory, result, read_status, details=None):
    seen = set()
    human = False
    review_ids = []
    if details is not None:
        details["review_ids"] = review_ids
    while True:
        if details is not None:
            details["latest_review_id"] = None
        if directory in seen:
            return "failed"
        seen.add(directory)
        if details is not None:
            details["latest_lead_id"] = directory.name
            details["latest_review_skipped"] = result.get("review_skipped")
        if result.get("missing"):
            if details is not None:
                details["missing_task"] = result["missing"]
            return "unverified"
        status = result["status"]
        if status == "running":
            if (directory / "validating").exists():
                return "validating"
            return "fixing" if len(seen) > 1 else "running"
        if status != "succeeded":
            return status
        if (result.get("incomplete_nodes") or _acceptance_failed(result) or result.get("pending_children") or result.get("failed_children") or result.get("unintegrated_children")
                or isinstance(result.get("integration"), dict) and result["integration"].get("status") == "failed"):
            return "failed"
        human |= bool(result.get("needs_human"))
        review = result.get("review_id")
        if not review:
            if human:
                return "needs_human"
            # 返工前已有驳回；只有新的独立结论能解除驳回。
            if review_ids:
                return "unverified"
            if result.get("review_skipped") not in (None, "没有代码改动", "独立审查已关闭"):
                return "unverified"
            return "passed" if result.get("validation") == "passed" else "unverified"
        if review in review_ids:
            return "failed"
        check = read_status(directory.parent / review)
        if check.get("missing"):
            if details is not None:
                details["missing_task"] = check["missing"]
            return "unverified"
        review_ids.append(review)
        if details is not None:
            details["latest_review_id"] = review
        if check["status"] == "running":
            return "reviewing"
        if check["status"] != "succeeded":
            return "unverified"
        if check.get("review_stale"):
            # 送审后代码又被改动，裁判结论不覆盖当前代码
            if details is not None:
                details["review_stale"] = check["review_stale"]
            return "unverified"
        human |= bool(check.get("needs_human"))
        if not check.get("autofix_id"):
            if human:
                return "needs_human"
            if check.get("verdict_value") == "fail":
                return "rejected"
            if check.get("verdict_value") != "pass":
                return "unverified"
            return "passed" if result.get("validation") == "passed" else "reviewed"
        directory = directory.parent / check["autofix_id"]
        result = read_status(directory)
