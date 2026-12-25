from agent_hub.decisions import is_decision, report_human_items


def _section(body: str) -> str:
    return f"## 需要用户决定的事项\n{body}"


def test_empty_list_markers():
    for body in ("- 无", "- 没有", "1. 暂无", "暂无。", "- 没有。", "* 无", "1) 没有", "- 无\n- 没有"):
        assert report_human_items(_section(body)) == [], body
    assert report_human_items(_section("- 无\n2. 端口用 80 还是 8080")) == ["端口用 80 还是 8080"]


def test_env_words_keep_real_decisions():
    assert is_decision("是否授权把日志写到临时目录")
    assert is_decision("缓存放临时目录还是项目目录")
    assert is_decision("部署前需确定临时目录配额")
    assert is_decision("删除 __pycache__，并确认端口用 80 还是 8080")
    assert not is_decision("要不要删 __pycache__")
    assert not is_decision("请清理临时目录里的临时文件")
    assert not is_decision("临时目录中审查环境无法实际运行，pytest 被权限模式拒绝")
    assert not is_decision("未能实际执行，只做了静态推演")
    body = (
        "1. 是否授权清理临时文件里的用户数据\n"
        "2. 删掉 .pytest_cache\n"
        "3. 删除 __pycache__，端口用 80 还是 8080\n"
        "4. 权限模式拒绝，无法实际执行\n"
        "## 结论\n临时目录可以删\n"
    )
    assert report_human_items(_section(body)) == [
        "是否授权清理临时文件里的用户数据",
        "删除 __pycache__，端口用 80 还是 8080",
    ]


def test_permission_is_preserved_with_environment_or_cleanup():
    for question in ("是否允许将客户导出文件保存到临时目录？", "是否允许删除临时目录中的客户数据？",
                     "审查环境无法运行测试时能否部署？", "请确认是否保留 node_modules",
                     "node_modules 要打包进交付物吗？"):
        assert report_human_items(_section("- " + question)) == [question]


_ACCEPT_JSON = '{"items":[{"id":"A1","passed":true,"evidence":"pytest 3 passed"}]}'


def test_acceptance_block_is_not_decision():
    fenced = f"## 需要用户决定的事项\n无\n\n```hub_acceptance\n{_ACCEPT_JSON}\n```\n"
    bare = f"## 需要用户决定的事项\n无\n\nhub_acceptance\n{_ACCEPT_JSON}\n"
    multi = ("## 需要用户决定的事项\n- 无\nhub_acceptance\n"
             '{\n  "items": [\n    {"id": "A1", "passed": false, "evidence": "见 ## 结论"}\n  ]\n}\n## 结论\n完成\n')
    for report in (fenced, bare, multi):
        assert report_human_items(report) == [], report


def test_acceptance_block_keeps_real_items_around_it():
    report = (f"## 需要用户决定的事项\n- 是否授权部署到生产？\nhub_acceptance\n{_ACCEPT_JSON}\n"
              "- 端口用 80 还是 8080\n")
    assert report_human_items(report) == ["是否授权部署到生产？", "端口用 80 还是 8080"]
    fenced = (f"## 需要用户决定的事项\n1. 是否允许删除客户数据？\n```hub_acceptance\n{_ACCEPT_JSON}\n```\n"
              "2. 方案 A 还是方案 B\n")
    assert report_human_items(fenced) == ["是否允许删除客户数据？", "方案 A 还是方案 B"]
    # 同一行的 hub_acceptance 不是独占行，JSON 不完整或不是验收结构时都不吞
    assert report_human_items("## 需要用户决定的事项\n- 是否授权 hub_acceptance 写入？\n") == [
        "是否授权 hub_acceptance 写入？"]
    broken = "## 需要用户决定的事项\nhub_acceptance\n{\"items\": [\n- 是否授权发布？\n"
    assert "是否授权发布？" in "\n".join(report_human_items(broken))
    other = '## 需要用户决定的事项\nhub_acceptance\n{"question":"是否授权发布？"}\n'
    assert report_human_items(other) != []


_SELF_NOTE = ("add 节点的执行者上报过一个 L1 问题：当时 double.py 还不存在，所以 check.py 跑不通。"
              "后续的 double 节点已经补上 double.py，check.py 也已通过，这个问题由主控归类为 self，不需要用户处理。")


def test_self_handled_l1_note_after_empty_is_not_decision():
    assert report_human_items(f"## 需要用户决定的事项\n无\n{_SELF_NOTE}\n") == []
    assert report_human_items(f"## 需要用户决定的事项\n无\n{_SELF_NOTE}\n\n## 结论\n完成\n") == []


def test_self_handled_l1_note_keeps_real_requests():
    head = "## 需要用户决定的事项\n无\n"
    for extra in ("请确认是否发布。", "是否发布到生产", "要发布吗？", "需要你审批上线"):
        items = report_human_items(head + _SELF_NOTE + extra + "\n")
        assert items and extra in items[0], extra
    # Kiro 会插入空行，后续真实请求不能丢
    assert report_human_items(head + "\n" + _SELF_NOTE + "\n") == []
    assert "请审批上线" in report_human_items(head + "\n" + _SELF_NOTE + "\n\n请审批上线")[0]
    assert report_human_items(head + "- " + _SELF_NOTE + "\n") != []
    assert report_human_items(head + _SELF_NOTE.replace("，不需要用户处理", "") + "\n") != []
    assert report_human_items(head + _SELF_NOTE + "\n请审批上线\n") != []


def test_acknowledged_choice_and_rendered_notification():
    body = '无（已确认：只统计销售额，退款单列）'
    note = '\nhub_issue JSON\n{"category":"notify","reason":"已按用户确认的口径实现"}'
    assert not report_human_items(_section(body))
    assert not report_human_items(_section(body + note))
    assert not report_human_items(_section("无" + note))
    for other in (body + '\n是否上线？', body + note.replace('notify','approval'),
                  body + note + '\n请审批', '无（已确认：是否上线）', body + note[:-1]):
        assert report_human_items(_section(other))


def test_report_groups_only_fields_of_one_decision():
    from agent_hub.decisions import report_fields, same_report_issue
    report = _section("""- **是什么：** 要不要清理或归档这批测试目录？
- **为什么要你定：** 操作无法撤销。
- **选项：**
  - A：全部打包归档
  - B：暂时不处理
- **建议：** 选 B
- **问题**：选择端口
- **理由**：端口占用
- 是否部署？""")
    first, second, third = report_human_items(report)
    fields = report_fields(first)
    assert fields == dict(question="要不要清理或归档这批测试目录？", reason="操作无法撤销。",
                          options=["A：全部打包归档", "B：暂时不处理"], recommendation="选 B")
    issue = dict(question="是否批准清理/归档测试目录？", options=["A: 打包后删除", "B: 暂不处理"])
    assert same_report_issue(fields, issue)
    assert not same_report_issue(fields, dict(issue, question="是否导出销售数据？"))
    assert not same_report_issue(fields, dict(issue, options=["A: 保留", "B: 删除"]))
    assert report_fields(second) == dict(question="选择端口", reason="端口占用")
    assert third == "是否部署？"


def test_decision_options_stop_before_script_and_handoff():
    from agent_hub.decisions import report_fields, same_report_issue
    report = _section("""- **是什么：** 怎么让已批准的方案 A 能执行。
- **为什么要你定：** 我不能自己扩大任务的可写范围。
- **选项：**
  - A（建议）：新建任务，设置可写目录。
  - B：手动运行脚本。
  - C：放弃。

脚本如下
```bash
echo test
```""")
    item, = report_human_items(report)
    fields = report_fields(item)
    assert len(fields["options"]) == 3 and "echo" not in str(fields["options"])
    assert same_report_issue(fields, dict(question="已批准方案 A，需要扩大可写范围？",
                                        reason="可写范围由任务配置决定",
                                        options=["A: 扩大可写范围后重新派发本任务", "B: 用户手动运行脚本", "C: 放弃"]))
