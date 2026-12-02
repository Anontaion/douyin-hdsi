# 第三方来源

本项目的浏览器层**不在本仓库内**，运行时依赖：

- [astrbot_plugin_douyin_dm](https://github.com/lxy005tt-collab/astrbot_plugin_douyin_dm)（MIT）
  - `mimi_douyin`：Playwright worker、DOM 读取、Ledger、发送回执
  - 上游参考：[popohuan/douyin-bot](https://github.com/popohuan/douyin-bot)（MIT）
- HDS Interlude（AGPL-3.0）：<https://gitee.com/MomoiCore/hds-interlude>
  - 本项目不修改、不链接其源码；适配器通过 Koishi 公共 API 提供 `platform=douyin` 会话

本项目自身代码：MIT。
