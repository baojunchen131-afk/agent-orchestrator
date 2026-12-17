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
