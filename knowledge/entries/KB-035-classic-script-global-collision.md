# KB-035 前端多个脚本声明同名顶层常量，后加载的脚本整个失效

关键词: Identifier has already been declared, SyntaxError, 顶层 const, index.html, 静态脚本
症状: 某个页面（如配置页模板编辑）空白或按钮无反应，控制台报 Identifier 'X' has already been declared
根因: 已确认
状态: 已修复

## 现象

派发页重构时，`dispatch-state.js` 与 `app-templates.js` 各自声明了顶层 `const SAVER_LOCK`，并各有一个 `templateMode` 函数。

## 根因

`index.html` 用普通 `<script>` 加载多个文件，它们共享同一个全局词法作用域。重复的顶层 `const` / `let` 会让后加载的整个脚本抛出 SyntaxError 而不执行；重复的函数声明不报错，但后者静默覆盖前者。

## 处理

已修复：`app-templates.js` 中改名为 `TEMPLATE_SAVER_LOCK`、`templateEditMode`。新增脚本时先用 `grep -w` 检查同名顶层标识符。

## 验证命令

```sh
node --test tests/app_boot.test.cjs
```

## 回归证据

`tests/app_boot.test.cjs` 按 index.html 顺序把全部脚本加载到同一个 vm 上下文，重复的顶层常量会让该测试失败。

## 未解决风险

重复的函数声明不会被该测试发现，只能靠命名前缀和检查。
