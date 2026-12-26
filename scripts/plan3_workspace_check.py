"""Plan3 B 阶段工作区验收：临时 Hub + 临时 Git 仓库，经网页接口走完整生命周期（不碰真实项目）。

创建开发 / 审查副本 → 盘点 → 归档（原目录保留）→ 删除原目录（单独确认）→ 恢复 → 归档目录不能作派发目标。
可选 --legacy <千机根目录>：只读检查已有历史归档批次（只读 manifest.json，前后核对未被修改）。
用法：.venv/bin/python scripts/plan3_workspace_check.py [--legacy ~/baojun/agentpilot]
"""
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--legacy", type=Path)
    args = parser.parse_args()
    base = Path(tempfile.mkdtemp(prefix="plan3-ws-")).resolve()
    work, pilot, home = base / "workspace", base / "agentpilot", base / "home"
    src = work / "proj"
    src.mkdir(parents=True)
    for k in ("development", "review", "acceptance", "temp", "archive"):
        (pilot / k).mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    subprocess.run(["git", "-C", str(src), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "i"], check=True)
    os.environ.update(AGENT_HUB_HOME=str(home), AGENT_HUB_ALLOWED_ROOTS=str(work), AGENT_HUB_ENV_FILE=str(base / "none"),
                      AGENT_HUB_AGENTPILOT_ROOT=str(pilot))
    os.environ.pop("AGENT_HUB_PARENT_TASK", None)
    from starlette.testclient import TestClient
    from agent_hub import web
    c = TestClient(web.create_app("t", 8765), base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer t"})
    results = []

    def check(name, ok, detail=""):
        results.append(("PASS" if ok else "FAIL", name, detail))

    r = c.post("/api/workspaces", json={"kind": "review", "source": str(src), "purpose": "审查副本"}).json()
    ws = r.get("workspace", {})
    check("新建审查副本在 review 下且唯一", ws.get("path", "").startswith(str(pilot / "review")) and ws.get("commit"), str(r)[:120])
    r2 = c.post("/api/workspaces", json={"kind": "development", "source": str(src)}).json()["workspace"]
    check("新建开发副本在 development 下", r2["path"].startswith(str(pilot / "development")))
    bad = c.post("/api/workspaces", json={"kind": "archive"})
    check("不能在 archive 下新建", bad.status_code == 400)
    listing = c.get("/api/workspaces").json()
    row = next(w for w in listing["workspaces"] if w["id"] == ws["id"])
    check("盘点：刚克隆的副本可清理", row["reclaimable"], "；".join(row["reasons"]))
    Path(ws["path"], "notes.txt").write_text("x")
    row = next(w for w in c.get("/api/workspaces").json()["workspaces"] if w["id"] == ws["id"])
    check("盘点：有未提交文件时不可清理", not row["reclaimable"] and any("未提交" in x for x in row["reasons"]))
    pv = c.post(f"/api/workspaces/{ws['id']}/preview", json={}).json()["workspace"]
    a = c.post(f"/api/workspaces/{ws['id']}/archive", json={"confirm_state": pv})
    check("归档成功且原目录保留", a.status_code == 200 and Path(ws["path"]).exists(), a.text[:150])
    import os as _os
    (Path(ws["path"]) / "notes.txt").chmod(0o755)  # 归档后改执行位：删除必须被阻断
    blocked = c.post(f"/api/workspaces/{ws['id']}/remove", json={"confirmed": True})
    check("归档后执行位变化时删除被阻断", blocked.status_code == 400 and Path(ws["path"]).exists(), blocked.text[:120])
    (Path(ws["path"]) / "notes.txt").chmod(0o644)
    _os.symlink("notes.txt", Path(ws["path"]) / "link")  # 归档后新增符号链接
    blocked = c.post(f"/api/workspaces/{ws['id']}/remove", json={"confirmed": True})
    check("归档后新增符号链接时删除被阻断", blocked.status_code == 400, blocked.text[:120])
    (Path(ws["path"]) / "link").unlink()
    d0 = c.post(f"/api/workspaces/{ws['id']}/remove", json={})
    check("删除原目录需要单独确认", d0.status_code == 400 and Path(ws["path"]).exists())
    d1 = c.post(f"/api/workspaces/{ws['id']}/remove", json={"confirmed": True})
    check("确认后删除原目录", d1.status_code == 200 and not Path(ws["path"]).exists())
    rs = c.post(f"/api/workspaces/{ws['id']}/restore", json={})
    check("从归档恢复（含未跟踪文件与 Git 元数据）", rs.status_code == 200 and Path(ws["path"], "notes.txt").exists()
          and subprocess.run(["git", "-C", ws["path"], "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip() == ws["commit"])
    tgt = c.post("/api/dispatch/preview", json={"worker": "dsh", "cwd": str(pilot / "archive"), "prompt": "x"}).json()
    check("归档目录不能作为派发目标", tgt.get("ok") is False and "归档" in (tgt.get("error") or ""), str(tgt.get("error"))[:80])
    okd = c.post("/api/dispatch/preview", json={"worker": "dsh", "cwd": r2["path"], "prompt": "x"}).json()
    check("开发副本可以作为派发目标", okd.get("ok") is True, str(okd.get("error"))[:80])
    check("正式项目未被改动", subprocess.run(["git", "-C", str(src), "status", "--porcelain"], capture_output=True, text=True).stdout == "")
    if args.legacy:
        from agent_hub import config
        from agent_hub.workspace import registry
        root = args.legacy.expanduser().resolve()
        manifests = sorted((root / "archive").glob("*/manifest.json"))
        before = [(m, m.stat().st_mtime_ns, m.stat().st_size) for m in manifests]
        os.environ["AGENT_HUB_AGENTPILOT_ROOT"] = str(root)
        batches = registry.legacy_archives(config.load_settings())
        after = [(m, m.stat().st_mtime_ns, m.stat().st_size) for m in manifests]
        check("历史归档只读读取（清单未修改）", before == after and batches,
              "；".join(f"{b['batch']} {b.get('repositories')} 个、现存 {b.get('present')}" for b in batches))
    for status, name, detail in results:
        print(status, name, ("· " + detail) if detail and status == "FAIL" or (detail and "历史" in name) else "")
    bad = sum(s == "FAIL" for s, _, _ in results)
    print(f"PASS {len(results) - bad} · FAIL {bad}")
    print("RESULT", "FAIL" if bad else "PASS")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
