# 离线前端依赖

| 上游 npm 包及固定版本 | 本地资源 | 许可证 |
| --- | --- | --- |
| `@highlightjs/cdn-assets@11.9.0` | highlight.js 和 GitHub Dark 样式 | [BSD 3-Clause](highlight/LICENSE) |
| `katex@0.16.9` | KaTeX 脚本、样式及其引用的 WOFF2、WOFF 和 TTF 字体 | [MIT](katex/LICENSE) |
| `mermaid@10.6.1` | Mermaid UMD 脚本 | [MIT](mermaid/LICENSE) |

`mermaid.min.js` 中两处字符串字面量里的原始字符分别写成了 `\x01` 和 `\uFFFD`，
以通过仓库字符检查。转义前后的 JavaScript 字符串值相同。
