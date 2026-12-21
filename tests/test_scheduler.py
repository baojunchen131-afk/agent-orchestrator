"""主控批量 DAG 调度：校验、优先级与 FIFO、插队、失败阻塞、重入与并发去重。"""
import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import pytest

from agent_hub import hub, scheduler
from agent_hub.config import Settings

FAKE = str(Path(__file__).with_name("fake_worker.py"))


@pytest.fixture
def s(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(scheduler, "POLL_S", 0.05)
    return Settings(home=tmp_path / "home", allowed_roots=(work.resolve(),),
                    dsh_cmd=[sys.executable, FAKE], wb_cmd=[sys.executable, FAKE], max_running=4)


def record(s, number, worker="kiro", **extra):
    directory = hub.tasks_dir(s) / f"20261221-101010-{worker}-{number:06x}"
    directory.mkdir()
    meta = {"id": directory.name, "worker": worker, "created_at": time.time(), "cwd": str(s.allowed_roots[0]),
            "prompt": "lead", "timeout_s": 10, "argv": [sys.executable, "-c", "pass"], **extra}
    (directory / "meta.json").write_text(json.dumps(meta))
    return directory.name


@pytest.fixture
def lead(s, monkeypatch):
    owner = record(s, 1, role="lead")
    monkeypatch.setenv(hub.PARENT_ENV, owner)
    return owner


class FakeHub:
    """替代 hub.delegate：记录调用，按 capacity 模拟并发上限。"""

    def __init__(self, s, owner, capacity=10, delay=0.0):
        self.s, self.owner, self.capacity, self.delay = s, owner, capacity, delay
        self.calls, self.ids, self.keys, self.lock = [], {}, [], threading.Lock()

    def running(self):
        return [t for t in self.ids.values() if not (hub.tasks_dir(self.s) / t / "result.json").exists()]

    def __call__(self, worker, prompt, cwd, timeout_s, settings, source="mcp", isolate=False, depends_on=None,
                 schedule_key=None):
        assert source == "mcp" and cwd == str(self.s.allowed_roots[0])
        with self.lock:
            if len(self.running()) >= self.capacity:
                raise hub.HubError(f"同时运行的任务已达上限 {self.capacity}，请等待已有任务结束")
            if "ZERO" in prompt:
                raise hub.HubError("预算超限：并行子任务数 已用 0 / 限额 0，已停止新增开销")
            if "BAD" in prompt:
                raise hub.HubError("预算超限：子任务总次数 已用 3 / 限额 3")
            time.sleep(self.delay)
            task_id = record(self.s, len(self.calls) + 100, "dsh", parent_id=self.owner, prompt=prompt,
                             depends_on=depends_on or [], schedule_key=schedule_key)
            (hub.tasks_dir(self.s) / task_id / "runner.pid").write_text(str(__import__("os").getpid()))
            self.calls.append({"prompt": prompt, "isolate": isolate, "depends_on": depends_on})
            self.keys.append(schedule_key)
            self.ids[prompt] = task_id
            return {"task_id": task_id}

    def finish(self, prompt, status="succeeded"):
        (hub.tasks_dir(self.s) / self.ids[prompt] / "result.json").write_text(json.dumps({"status": status}))


def run(s, tasks=None, wait_s=0):
    return asyncio.run(scheduler.schedule(s, tasks=tasks, wait_s=wait_s))


def states(result):
    return {n["id"]: n["status"] for n in result["nodes"]}


@pytest.mark.parametrize("tasks, match", [
    ([{"id": "a", "prompt": "x", "depends_on": ["b"]}, {"id": "b", "prompt": "y", "depends_on": ["a"]}], "成环"),
    ([{"id": "a", "prompt": "x", "depends_on": ["a"]}], "成环"),
    ([{"id": "a", "prompt": "x", "depends_on": ["zz"]}], "不在本批"),
    ([{"id": "a", "prompt": "x"}, {"id": "a", "prompt": "y"}], "重复"),
    ([{"id": "a", "prompt": "x", "priority": "1"}], "整数"),
    ([{"id": "a", "prompt": " "}], "prompt"),
    ([{"id": "a", "prompt": "x", "cwd": "/tmp"}], "未知字段"),
    ([], "非空"),
])
def test_whole_batch_validated_before_dispatch(s, lead, monkeypatch, tasks, match):
    fake = FakeHub(s, lead)
    monkeypatch.setattr(hub, "delegate", fake)
    ok = {"id": "ok", "prompt": "independent"}
    with pytest.raises(hub.HubError, match=match):
        run(s, [ok, *tasks] if tasks else tasks)
    assert fake.calls == [] and scheduler.view(hub.task_path(lead, s)) == {"nodes": []}


def test_priority_then_fifo_without_preemption(s, lead, monkeypatch):
    fake = FakeHub(s, lead, capacity=1)
    monkeypatch.setattr(hub, "delegate", fake)
    tasks = [{"id": "a", "prompt": "A"}, {"id": "b", "prompt": "B", "priority": 5},
             {"id": "c", "prompt": "C", "priority": 5}, {"id": "d", "prompt": "D"}]
    first = run(s, tasks)
    assert states(first) == {"a": "queued", "b": "running", "c": "queued", "d": "queued"}
    assert first["done"] is False and "schedule_tasks()" in first["hint"]
    for prompt in "BCAD":
        fake.finish(prompt)
        result = run(s)
        assert sum(n["status"] == "running" for n in result["nodes"]) == (0 if prompt == "D" else 1)
    assert [c["prompt"] for c in fake.calls] == ["B", "C", "A", "D"]
    assert run(s)["done"] is True


def test_prioritize_jumps_queue_only_for_queued(s, lead, monkeypatch):
    fake = FakeHub(s, lead, capacity=1)
    monkeypatch.setattr(hub, "delegate", fake)
    run(s, [{"id": "a", "prompt": "A"}, {"id": "b", "prompt": "B"}, {"id": "c", "prompt": "C"}])
    with pytest.raises(hub.HubError, match="排队"):
        scheduler.prioritize(s, lead, "a", 9)
    with pytest.raises(hub.HubError, match="不存在"):
        scheduler.prioritize(s, lead, "zz", 9)
    view = scheduler.prioritize(s, lead, "c", 9)
    assert {n["id"]: n["priority"] for n in view["nodes"]} == {"a": 0, "b": 0, "c": 9}
    fake.finish("A")
    assert states(run(s))["c"] == "running"
    assert [c["prompt"] for c in fake.calls] == ["A", "C"]


def test_failure_blocks_downstream_only_and_real_depends_on(s, lead, monkeypatch):
    fake = FakeHub(s, lead)
    monkeypatch.setattr(hub, "delegate", fake)
    tasks = [{"id": "a", "prompt": "A"}, {"id": "b", "prompt": "B", "depends_on": ["a"]},
             {"id": "c", "prompt": "C", "depends_on": ["b"]}, {"id": "x", "prompt": "X"},
             {"id": "y", "prompt": "Y", "depends_on": ["x"], "isolate": True}, {"id": "z", "prompt": "BAD"}]
    run(s, tasks)
    fake.finish("A", "failed")
    fake.finish("X")
    result = run(s)
    assert states(result) == {"a": "failed", "b": "blocked", "c": "blocked", "x": "succeeded",
                              "y": "running", "z": "failed"}
    assert "预算超限" in next(n for n in result["nodes"] if n["id"] == "z")["error"]
    call = next(c for c in fake.calls if c["prompt"] == "Y")
    assert call == {"prompt": "Y", "isolate": True, "depends_on": [fake.ids["X"]]}
    fake.finish("Y")
    final = run(s)
    assert final["done"] is True and final["counts"]["blocked"] == 2
    assert scheduler.incomplete(hub.task_path(lead, s)) == ["a", "b", "c", "z"]


def test_reentry_is_idempotent_and_rejects_new_batch_until_done(s, lead, monkeypatch):
    fake = FakeHub(s, lead)
    monkeypatch.setattr(hub, "delegate", fake)
    batch = [{"id": "a", "prompt": "A"}, {"id": "b", "prompt": "B", "depends_on": ["a"]}]
    run(s, batch)
    run(s, batch)
    run(s)
    assert len(fake.calls) == 1
    with pytest.raises(hub.HubError, match="未结束"):
        run(s, [{"id": "n", "prompt": "N"}])
    fake.finish("A")
    run(s, batch)
    fake.finish("B")
    assert run(s)["done"] is True and len(fake.calls) == 2
    run(s, [{"id": "n", "prompt": "N"}])  # 上一批结束后可以提交新批
    assert len(fake.calls) == 3


def interrupted(s, lead, tasks):
    directory = hub.task_path(lead, s)
    nodes = scheduler.validate(tasks)
    for node in nodes:
        node["dispatching_at"] = time.time()
    data = {"batch": "b1", "request": scheduler._request(nodes), "nodes": nodes}
    scheduler._save(directory, data)
    return {n["id"]: scheduler._key(lead, data, n) for n in nodes}


def test_interrupted_dispatch_is_claimed_by_exact_key_only(s, lead, monkeypatch):
    fake = FakeHub(s, lead)
    monkeypatch.setattr(hub, "delegate", fake)
    keys = interrupted(s, lead, [{"id": "a", "prompt": "SAME"}, {"id": "b", "prompt": "SAME"}])
    assert len(set(keys.values())) == 2
    # 同 prompt、同时间段、无键或键不同的子任务都不能被认领
    fake("dsh", "SAME", str(s.allowed_roots[0]), None, s)
    fake("dsh", "SAME", str(s.allowed_roots[0]), None, s, schedule_key=f"{lead}:other:a")
    child = fake("dsh", "SAME", str(s.allowed_roots[0]), None, s, schedule_key=keys["b"])["task_id"]
    result = run(s)
    task_ids = {n["id"]: n["task_id"] for n in result["nodes"]}
    assert task_ids["b"] == child and task_ids["a"] not in (None, child)
    assert len(fake.calls) == 4 and fake.keys[-1] == keys["a"]  # a 未找到精确键，重新派发且带键


def test_dispatch_passes_stable_unique_keys(s, lead, monkeypatch):
    fake = FakeHub(s, lead)
    monkeypatch.setattr(hub, "delegate", fake)
    batch = [{"id": "a", "prompt": "A"}, {"id": "b", "prompt": "B"}]
    run(s, batch)
    data = json.loads((hub.task_path(lead, s) / scheduler.SCHEDULE).read_text())
    assert fake.keys == [f"{lead}:{data['batch']}:a", f"{lead}:{data['batch']}:b"]
    for key, task_id in zip(fake.keys, (n["task_id"] for n in data["nodes"])):
        assert json.loads((hub.task_path(task_id, s) / "meta.json").read_text())["schedule_key"] == key
    fake.finish("A")
    fake.finish("B")
    run(s)
    run(s, [{"id": "a", "prompt": "A2"}])
    new = json.loads((hub.task_path(lead, s) / scheduler.SCHEDULE).read_text())["batch"]
    assert new != data["batch"] and fake.keys[-1] == f"{lead}:{new}:a"


def test_interrupted_legacy_record_without_batch_is_not_redispatched(s, lead, monkeypatch):
    fake = FakeHub(s, lead)
    monkeypatch.setattr(hub, "delegate", fake)
    nodes = scheduler.validate([{"id": "a", "prompt": "A"}])
    nodes[0]["dispatching_at"] = time.time()
    scheduler._save(hub.task_path(lead, s), {"request": scheduler._request(nodes), "nodes": nodes})
    with pytest.raises(hub.HubError, match="批次键"):
        run(s)
    assert fake.calls == []


def test_zero_limit_fails_instead_of_queueing_forever(s, lead, monkeypatch):
    fake = FakeHub(s, lead, capacity=0)
    monkeypatch.setattr(hub, "delegate", fake)
    result = run(s, [{"id": "a", "prompt": "A"}, {"id": "b", "prompt": "B", "depends_on": ["a"]}])
    assert result["done"] is True and states(result) == {"a": "failed", "b": "blocked"}
    fake = FakeHub(s, lead)
    monkeypatch.setattr(hub, "delegate", fake)
    (hub.task_path(lead, s) / scheduler.SCHEDULE).unlink()
    result = run(s, [{"id": "z", "prompt": "ZERO"}])
    assert states(result) == {"z": "failed"} and "限额 0" in result["nodes"][0]["error"]
    assert scheduler._transient("同时运行的任务已达上限 10，请等待") and not scheduler._transient("已达上限 0，请等待")


def test_failed_batch_cannot_be_overwritten(s, lead, monkeypatch):
    fake = FakeHub(s, lead)
    monkeypatch.setattr(hub, "delegate", fake)
    run(s, [{"id": "a", "prompt": "A"}, {"id": "b", "prompt": "B", "depends_on": ["a"]}])
    fake.finish("A", "failed")
    assert run(s)["done"] is True
    with pytest.raises(hub.HubError, match="不能用新批次覆盖"):
        run(s, [{"id": "n", "prompt": "N"}])
    assert scheduler.incomplete(hub.task_path(lead, s)) == ["a", "b"] and len(fake.calls) == 1


def test_succeeded_batch_replay_not_redispatched(s, lead, monkeypatch):
    fake = FakeHub(s, lead)
    monkeypatch.setattr(hub, "delegate", fake)
    old = [{"id": "a", "prompt": "A"}]
    run(s, old)
    fake.finish("A")
    assert run(s)["done"] is True
    run(s, [{"id": "n", "prompt": "N"}])
    replay = run(s, old)
    assert replay["done"] is True and states(replay) == {"a": "succeeded"} and "未重新派发" in replay["hint"]
    assert [c["prompt"] for c in fake.calls] == ["A", "N"]
    data = json.loads((hub.task_path(lead, s) / scheduler.SCHEDULE).read_text())
    assert [n["id"] for n in data["nodes"]] == ["n"] and data["history"][0]["request"] == scheduler._request(
        scheduler.validate(old))
    fake.finish("N")
    run(s)
    assert run(s, old)["hint"].endswith("未重新派发") and len(fake.calls) == 2


def test_prioritize_requires_active_lead(s, lead, monkeypatch):
    monkeypatch.setattr(hub, "delegate", FakeHub(s, lead, capacity=1))
    run(s, [{"id": "a", "prompt": "A"}, {"id": "b", "prompt": "B"}])
    (hub.task_path(lead, s) / "closing").write_text("")
    with pytest.raises(hub.HubError, match="收尾"):
        scheduler.prioritize(s, lead, "b", 9)
    assert {n["id"]: n["priority"] for n in scheduler.view(hub.task_path(lead, s))["nodes"]} == {"a": 0, "b": 0}


def test_concurrent_calls_never_dispatch_twice(s, lead, monkeypatch):
    fake = FakeHub(s, lead, capacity=2, delay=0.05)
    monkeypatch.setattr(hub, "delegate", fake)
    run(s, [{"id": f"n{i}", "prompt": f"P{i}"} for i in range(6)])
    stop = threading.Event()

    def finisher():
        while not stop.is_set():
            for prompt in list(fake.ids):
                path = hub.tasks_dir(s) / fake.ids[prompt] / "result.json"
                if not path.exists():
                    path.write_text(json.dumps({"status": "succeeded"}))
            time.sleep(0.02)

    errors = []

    def caller():
        try:
            run(s, wait_s=5)
        except Exception as exc:  # pragma: no cover - 失败时汇报
            errors.append(exc)

    threads = [threading.Thread(target=finisher), *(threading.Thread(target=caller) for _ in range(4))]
    for t in threads[1:]:
        t.start()
    threads[0].start()
    for t in threads[1:]:
        t.join(15)
    stop.set()
    threads[0].join()
    assert not errors
    prompts = [c["prompt"] for c in fake.calls]
    assert sorted(prompts) == [f"P{i}" for i in range(6)]
    assert run(s)["done"] is True


def test_only_running_lead(s, lead, monkeypatch):
    monkeypatch.setattr(hub, "delegate", FakeHub(s, lead))
    worker = record(s, 50, "dsh", parent_id=lead)
    monkeypatch.setenv(hub.PARENT_ENV, worker)
    with pytest.raises(hub.HubError, match="主控"):
        run(s, [{"id": "a", "prompt": "A"}])
    monkeypatch.delenv(hub.PARENT_ENV)
    with pytest.raises(hub.HubError, match="主控"):
        run(s, [{"id": "a", "prompt": "A"}])
    monkeypatch.setenv(hub.PARENT_ENV, lead)
    with pytest.raises(hub.HubError, match="没有调度"):
        run(s)
    (hub.task_path(lead, s) / "closing").write_text("")
    with pytest.raises(hub.HubError, match="收尾"):
        run(s, [{"id": "a", "prompt": "A"}])


def test_real_delegate_chain(s, lead):
    tasks = [{"id": "a", "prompt": "first", "worker": "dsh"},
             {"id": "b", "prompt": "second", "worker": "dsh", "depends_on": ["a"]}]
    result = run(s, tasks, wait_s=30)
    assert result["done"] is True and states(result) == {"a": "succeeded", "b": "succeeded"}
    ids = {n["id"]: n["task_id"] for n in result["nodes"]}
    meta = json.loads((hub.task_path(ids["b"], s) / "meta.json").read_text())
    assert meta["parent_id"] == lead and meta["depends_on"] == [ids["a"]] and meta["source"] == "mcp"
