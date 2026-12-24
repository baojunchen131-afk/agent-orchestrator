"use strict";
// agent-hub 前端：原生 JS，无第三方依赖。所有数据都通过 textContent 渲染，不拼接 HTML。
// 各页面在 app-*.js 中，按 index.html 的顺序加载；全部加载后启动路由。
route();
