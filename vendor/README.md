# vendor/ 本地化前端静态资源

本站使用的 docsify 核心、主题、插件与 Prism 语言组件全部固定确切版本并随仓库本地发布，避免 CDN 单点故障、版本漂移（如 `docsify@4` 拉浮动版本、`prismjs@1` 拉跨大版本）与封面/徽章外网阻塞。所有文件直接取自对应 npm 官方 tarball（`https://registry.npmjs.org/<包名>/-/<包名>-<版本>.tgz`）。

## 精确版本与来源

| 本地路径 | npm 包与确切版本 | 包内原始路径 | 说明 |
|----------|------------------|--------------|------|
| `docsify/lib/docsify.min.js` | `docsify@4.13.1` | `lib/docsify.min.js` | docsify 4.x 最新版（精确锁 4.13.1，非 `4` 浮动） |
| `docsify/lib/themes/vue.css` | `docsify@4.13.1` | `lib/themes/vue.css` | 已移除指向 `fonts.googleapis.com` 的外部字体 URL（改由 `index.html` 系统字体栈提供），其余规则保持上游原样 |
| `docsify/lib/plugins/search.min.js` | `docsify@4.13.1` | `lib/plugins/search.min.js` | 官方内置搜索插件 |
| `docsify/lib/plugins/zoom-image.min.js` | `docsify@4.13.1` | `lib/plugins/zoom-image.min.js` | 官方图片缩放插件 |
| `docsify/lib/plugins/emoji.min.js` | `docsify@4.13.1` | `lib/plugins/emoji.min.js` | 官方 Emoji 插件 |
| `prism/components/prism-c.min.js` 等 9 个语言包 | `prismjs@1.30.0` | `components/prism-*.min.js` | c / cpp / csharp / glsl / gdscript / bash / python / yaml / ini；加载顺序保证 `c` 在 `cpp`/`csharp`/`glsl` 之前 |
| `docsify-pagination/docsify-pagination.min.js` | `docsify-pagination@2.10.1` | `dist/docsify-pagination.min.js` | 上一章节 / 下一章节导航插件 |
| `docsify-pagination/src/stylesheet.css` | `docsify-pagination@2.10.1` | `src/stylesheet.css` | 分页条样式 |
| `docsify-count/countable.min.js` | `docsify-count@1.1.0` | `dist/countable.min.js` | 文章字数统计插件（配置 `language: 'chinese'`） |

## 有意不引入的插件

- `external-script`：允许 Markdown 动态注入外部 `<script>`，存在安全与离线风险，已从页面彻底移除（`index.html` 也不再引用它）。
- `docsify-toc`：会额外生成一块大目录，与 `loadSidebar` 侧边栏目录重复（首屏被大段目录占满）。已移除，只保留核心侧边栏 `loadSidebar` + `subMaxLevel` 章内目录。

## 许可证与维护

- `docsify` / `prismjs` / `docsify-pagination`：MIT 许可证。
- `docsify-count`：上游包内声明见原仓库（保留上游 `dist` 原文件未改逻辑（本地存放路径避开仓库 `.gitignore` 的 `dist/` 忽略规则，确保全部被 git 跟踪））。
- 升级任一 vendor 文件时必须同时更新上表版本号、`index.html` 对应引用（如有路径变化）以及 `vendor/README.md` 校验说明，并在本地 HTTP 预览中实测封面与文章页。
