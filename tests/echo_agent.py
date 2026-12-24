"""只用于测试的 Worker 适配器：经 AGENT_HUB_AGENTS 注册，用 fake_worker.py 模拟 CLI，输出自带会话标识。"""
import json
import sys
from pathlib import Path

from agent_hub.agents.base import Adapter, Capabilities, Parsed, Prepared

FAKE = str(Path(__file__).with_name("fake_worker.py"))


class EchoAdapter(Adapter):
    name, label = "echo", "Echo"
    capabilities = Capabilities(worker=True, session_ids=True)
    prepare_roles = ("worker",)

    def command(self, settings):
        return [sys.executable, FAKE]

    def prepare(self, prompt, settings, *, role="worker", cwd=None, **options):
        self.check_role(role)
        return Prepared(argv=[*self.command(settings), "-p"], stdin="ECHO " + prompt)  # -p：假 CLI 输出一行 JSON 结果

    def parse_result(self, stdout):
        for line in reversed(stdout.strip().splitlines()):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict) and "result" in data:
                return Parsed(text=str(data["result"]), extra={"session_id": "echo-" + str(data.get("session_id"))})
        return Parsed(text=stdout, extra={})

    def failure(self, parsed, result, meta, task_dir):
        if "REPORTBAD" in parsed.get("text", ""):
            result.update(status="failed", error="echo 报告失败")


class RandomNamed(EchoAdapter):
    name = "random"


class DshClash(EchoAdapter):
    name = "dsh"
