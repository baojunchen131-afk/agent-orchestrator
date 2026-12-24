"""D4 安装与升级检查：在临时虚拟环境安装打包产物，启动网页和 MCP 入口，运行 Runner，并读取旧任务记录。

不写入用户的 Hub 数据目录；旧任务只复制到临时目录中读取。用法：
.venv/bin/python scripts/plan2_install_check.py [--old-home ~/.agent-hub] [--samples 20]
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(cmd, **kw):
    print("$", " ".join(map(str, cmd))[:200], flush=True)
    done = subprocess.run(cmd, text=True, capture_output=True, **kw)
    if done.returncode:
        raise SystemExit(f"命令失败（{done.returncode}）：\n{done.stdout[-2000:]}\n{done.stderr[-3000:]}")
    return done


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--old-home", type=Path, default=Path.home() / ".agent-hub")
    parser.add_argument("--samples", type=int, default=20)
    args = parser.parse_args()
    base = Path(tempfile.mkdtemp(prefix="hub-install-"))
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_HUB_") and k.lower() not in (
        "http_proxy", "https_proxy", "all_proxy")}
    dist = base / "dist"
    run(["uv", "build", "--wheel", "--out-dir", str(dist)], cwd=ROOT, env=env)
    wheel, = dist.glob("*.whl")
    names = run([sys.executable, "-m", "zipfile", "-l", str(wheel)]).stdout
    for required in ("agent_hub/static/index.html", "agent_hub/static/app.js", "agent_hub/api/web.py",
                     "agent_hub/agents/registry.py", "agent_hub/decisions/__init__.py", "agent_hub/web.py"):
        assert required in names, f"安装包缺少 {required}"
    venv = base / "venv"
    run(["uv", "venv", "-q", str(venv)], env=env)
    py = venv / "bin" / "python"
    run(["uv", "pip", "install", "-q", "--python", str(py), str(wheel)], env=env)
    home, work = base / "home", base / "work"
    work.mkdir()
    env.update(AGENT_HUB_HOME=str(home), AGENT_HUB_ALLOWED_ROOTS=str(work), AGENT_HUB_ENV_FILE="/nonexistent")
    cwd = base  # 不在源码目录运行，确认使用的是安装后的包
    origin = run([str(py), "-c", "import agent_hub, agent_hub.web as w; print(agent_hub.__file__); print(w.STATIC)"],
                 cwd=cwd, env=env).stdout.split()
    assert str(venv) in origin[0] and Path(origin[1]).joinpath("index.html").exists(), origin
    hint = run([str(py), "-c", "from agent_hub import saver; print(saver.knowledge('Kiro 主控超时后没有重试'))"],
               cwd=cwd, env=env).stdout
    assert "KB-" in hint, "安装包中找不到排障知识库索引"
    print("knowledge ok", flush=True)
    assert "--port" in run([str(py), "-m", "agent_hub.web", "--help"], cwd=cwd, env=env).stdout  # 兼容入口的 __main__

    # 网页入口：启动、令牌、首页与静态文件
    port = free_port()
    web = subprocess.Popen([str(venv / "bin" / "agent-hub-web"), "--port", str(port)], cwd=cwd, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        token = None
        for _ in range(100):
            path = home / "web-token"
            if path.exists():
                token = path.read_text().strip()
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1) as r:
                        assert b"agent-hub" in r.read()
                    break
                except OSError:
                    pass
            time.sleep(0.2)
        assert token, "网页入口未启动"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/static/app.js", timeout=2) as r:
            assert r.status == 200
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/tasks", headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert json.loads(r.read()) is not None
        print("web ok", flush=True)
    finally:
        web.terminate()
        web.wait(10)

    # MCP 入口（agent-hub-mcp 与 python -m agent_hub.server）列出工具
    code = """
import asyncio, sys
from mcp import Client, StdioServerParameters
async def main(cmd):
    async with Client(StdioServerParameters(command=cmd[0], args=cmd[1:])) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        assert {"delegate_task", "wait_task", "schedule_tasks"} <= names, names
        print(len(names))
asyncio.run(main(sys.argv[1:]))
"""
    for cmd in ([str(venv / "bin" / "agent-hub-mcp")], [str(py), "-m", "agent_hub.server"]):
        print("mcp tools", run([str(py), "-c", code, *cmd], cwd=cwd, env=env).stdout.strip(), flush=True)

    # Runner 入口：执行一个最小任务并写出结果
    task = home / "tasks" / "20261224-120000-dsh-abcdef"
    task.mkdir(parents=True)
    task.joinpath("meta.json").write_text(json.dumps({
        "id": task.name, "worker": "dsh", "argv": [str(py), "-c", "print('runner ok')"], "cwd": str(work),
        "timeout_s": 30, "prompt": "x", "created_at": time.time()}))
    run([str(py), "-m", "agent_hub.runner", str(task)], cwd=cwd, env=env)
    result = json.loads(task.joinpath("result.json").read_text())
    assert result["status"] == "succeeded", result
    print("runner ok", flush=True)

    # 升级：旧任务记录可读、可判断能否续跑（复制样本到临时目录，只读）
    old = args.old_home / "tasks"
    copied = 0
    if old.is_dir():
        for folder in sorted(old.iterdir(), reverse=True):
            if copied >= args.samples or not (folder / "meta.json").exists():
                continue
            shutil.copytree(folder, home / "tasks" / folder.name, symlinks=True,
                            ignore=shutil.ignore_patterns("*.log"))
            copied += 1
    check = """
import json, sys
from agent_hub import config, hub, main_tasks
s = config.load_settings()
ok = resumable = 0
for t in hub.list_tasks(s, limit=1000):
    d = hub.detail(t["task_id"], s)
    assert isinstance(d["can_continue"], bool) and d["status"]
    ok += 1
    resumable += d["can_continue"]
rows = main_tasks.query(s)
print(ok, resumable, rows["counts"]["main"])
"""
    out = run([str(py), "-c", check], cwd=cwd, env=env).stdout.strip()
    print("old tasks readable", copied, out, flush=True)
    shutil.rmtree(base, ignore_errors=True)
    print("PASS", flush=True)


if __name__ == "__main__":
    main()
