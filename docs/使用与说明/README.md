# 使用说明与离线手册

本目录维护 GeoSpectrum 面向操作员的使用文档，包含独立 HTML 离线手册、可编辑的 Markdown 原文，以及软件内置「帮助 → 离线帮助」的维护说明。

## 快速导航

| 我要做什么 | 推荐入口 | 说明 |
|---|---|---|
| 离线阅读或分享完整手册 | [GeoSpectrum_使用手册.html](GeoSpectrum_使用手册.html) | 带目录与全文搜索的独立 HTML，双击即可用浏览器打开，分享时只需复制这一个文件 |
| 直接阅读或编辑手册原文 | [GeoSpectrum_使用说明.md](GeoSpectrum_使用说明.md) | Markdown 源文件，也是生成独立 HTML 手册的唯一正文来源 |
| 重新生成与校验独立 HTML 手册 | [手册源文件/README.md](手册源文件/README.md) | 说明 [build.mjs](手册源文件/build.mjs) 与 [verify.mjs](手册源文件/verify.mjs) 的依赖安装、构建与验证命令 |
| 维护软件内置「帮助 → 离线帮助」 | [离线帮助维护说明.md](离线帮助维护说明.md) | 对应后端 [offline_help.py](../../app/backend/modules/offline_help.py) 与前端 [helpIllustrations.ts](../../app/frontend/src/pages/help/helpIllustrations.ts)（33 个主题、6 张内置示例图） |

## 两套帮助的区别

| 形态 | 阅读入口 | 内容维护源 | 适用场景 |
|---|---|---|---|
| 独立离线 HTML 手册 | 双击 `GeoSpectrum_使用手册.html` | [GeoSpectrum_使用说明.md](GeoSpectrum_使用说明.md) | 完整操作说明、打印、离线转发与新成员培训 |
| 软件内置离线帮助 | 软件内「帮助 → 离线帮助」 | [offline_help.py](../../app/backend/modules/offline_help.py) | 操作时按主题/错误码快速检索（精简图文，沿用原 `DIRECT.CHM` 目录顺序） |

> 注：两套内容各自维护，修改菜单结构或核心操作流程时请按需同步检查两边。当前版本交付状态与未关闭项见 [当前交付与验收](../acceptance-reports/README.md)。

---

[当前交付与验收](../acceptance-reports/README.md) · [文档首页](../README.md)
