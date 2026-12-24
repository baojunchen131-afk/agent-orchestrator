# KB-033 整合核对的末尾换行放宽过宽：二进制和多个换行差异被判为已整合

关键词: 尚未整合到主工作区, _integrated, 末尾换行, 二进制, rstrip, verify_integration
症状: 子工作树的二进制文件只差末尾 0x0A 字节、或文本文件差多个末尾换行时，交付核对仍判为已整合
根因: 已确认
状态: 已修复

## 现象

独立验收在真实临时 Git 工作树中复现：二进制文件缺少末尾 0x0A 被判已整合；文本文件缺少多个末尾换行也被判已整合。两者都会让主仓库里实际不同的成果通过交付核对。

## 根因

KB-030 的修复在 `workspace._integrated` 中用 `read_bytes().rstrip(b"\r\n")` 比较两边内容，不区分文本和二进制，会去掉任意数量的末尾 CR/LF，还会把整个文件读入内存。

## 处理

已修复，改为默认严格比对（类型、执行位、SHA-256），只保留一种放宽：
- 文件后缀在 `_TEXT_SUFFIXES` 中，且两边都是 1 MiB 以内的 UTF-8 文本，ASCII 控制字符仅允许制表符、CR 和 LF；
- 其中一边恰好比另一边多一个末尾换行（`\n` 或 `\r\n`），且较短的一边不以换行结尾。

二进制、非 UTF-8、超过 1 MiB、多个末尾换行、换行风格不同、执行位不同、符号链接和文件缺失都严格判为未整合。大小差不是 1 或 2 字节、或文件超过上限时，仍流式计算摘要，不再把文件完整载入内存。

补充复现见 `test_eof_requires_known_text`。二进制 PGM 图片的两个像素值为 65 和 10 时，整个文件可以解码成 UTF-8。只检查编码会把缺少最后一个像素误当成缺少换行。未知后缀和无后缀文件按字节核对。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_integration_cache.py
```

## 回归证据

`test_trailing_newline_tolerance_in_real_worktree` 在真实 Git 工作树中覆盖 15 种情况（单个 LF、CRLF 的增删为已整合；两个和三个末尾换行、换行风格不同、二进制、非 UTF-8、大文件、内容差异、文件缺失为未整合）。另有 `test_exec_bit_and_symlink_stay_strict` 和 `test_no_full_read_when_sizes_rule_out_tolerance`。还原修复后其中 8 个用例失败。用新代码复核 F5 严格验收证据和原始临时仓库现场，结果仍为 PASS。

## 未解决风险

UTF-16 等非 UTF-8 文本只差末尾换行时会被判未整合，需要主控原样复制。这是有意偏向严格。
