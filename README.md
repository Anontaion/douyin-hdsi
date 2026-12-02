# douyin-hdsi

[![test](https://github.com/Anontaion/douyin-hdsi/actions/workflows/test.yml/badge.svg)](https://github.com/Anontaion/douyin-hdsi/actions/workflows/test.yml)

让 **HDS Interlude**（Koishi 叙事插件）接入**抖音私信 / 群聊**，附带刷视频、作品评论、AI 接管的可视化设置页。

抖音网页端没有开放私信 API，本项目用 Playwright 驱动一个真实的抖音网页窗口，把私信/群聊消息转成 Koishi 会话，交给 HDSI 处理记忆、上下文和回复。

```
抖音网页 ──Playwright──▶ 伴生桥(Python) ──HTTP+Token──▶ Koishi 适配器 ──session──▶ HDS Interlude
```

## 下载

- **一键部署包**：[Releases](https://github.com/Anontaion/douyin-hdsi/releases/latest) → `douyin-hdsi-deploy.zip`（含 Windows 内置 Python、离线依赖与引擎，解压即可部署）
- **只要适配器**：同一页面的 `koishi-plugin-adapter-douyin-dm-0.1.6.tgz`，在 Koishi 里 `yarn add` 这个文件即可

## 特性

- **私聊 / 群聊**：双向收发文本，群聊可伪装成 DIRECT 交给只处理私聊的 HDSI，也可由桥按人格回复。
- **多会话**：同时绑定多个私聊和群聊，设置页可视化切换、取消绑定，支持昵称 / 抖音号 / 群名称匹配。
- **可视化设置页**：`http://127.0.0.1:8788/setup?token=...`，纯服务端表单，不依赖浏览器脚本。
- **AI 接管**：自动 / 始终 HDSI / 始终桥三种模式，可填人格与剧本。
- **自动化**：按间隔刷推荐视频、给关注博主的新作品评论、把感兴趣的作品分享给指定会话；评论支持顶层评论与嵌套回复。
- **低内存浏览器**：默认关闭 GPU / 扩展 / 同步、限制渲染进程、窗口 960×720，可切无窗口运行。
- **不侵入 HDSI**：HDSI 本体不需要修改，适配器只依赖 Koishi 公共 API。

## 目录

| 路径 | 说明 |
| --- | --- |
| `packages/koishi-plugin-adapter-douyin-dm` | Koishi 适配器源码（TypeScript），`platform=douyin` |
| `release/` | 打包好的适配器 tgz，可直接装进 Koishi |
| `bridge/koishi_bridge.py` | Python 伴生桥：浏览器、轮询、发送、设置页 |
| `bridge/engine_patch/` | 给上游引擎打的补丁（嵌套回复、博主主页、低内存启动） |
| `deploy/` | 一键部署脚本、部署手册、诊断脚本 |
| `docs/` | 协议、多人防串、QQ 隔离等设计说明 |
| `vendor/wheels/` | 可选的离线 wheel 目录（默认空） |

## 快速开始（Windows）

前置：已装 Koishi Desktop 和 HDS Interlude；系统有 Python 3.10+（或使用打包版自带的 `runtime/python`）。

```bat
git clone <你的仓库地址> D:\Tools\douyin-hdsi
cd /d D:\Tools\douyin-hdsi
deploy\一键部署.bat
```

脚本会做这些事，全部用 Python 完成，不依赖 PowerShell `-ExecutionPolicy Bypass`（容易被杀软拦）：

1. 安装桥依赖（优先用 `vendor/wheels` 离线安装）；
2. 缺引擎时下载 [astrbot_plugin_douyin_dm](https://github.com/lxy005tt-collab/astrbot_plugin_douyin_dm) 并打补丁；
3. `yarn remove` 旧适配器后安装 `release/` 里的最新 tgz，**保留 `koishi.yml` 配置**，不会留下多个版本；
4. 启动桥并打开设置页。

然后在设置页：**打开抖音窗口 → 扫码登录 → 进入目标私信/群聊 → 绑定当前会话 → 开始监听**。

## 快速开始（macOS / Linux）

```bash
# 前置：Python 3.10+、Node.js 20+、ffmpeg
git clone <仓库地址> ~/Tools/douyin-hdsi && cd ~/Tools/douyin-hdsi
bash deploy/setup.sh
```

脚本会自动建 `.venv`、装依赖、下载并补丁引擎、找 Koishi 实例（`~/koishi`、`~/.koishi` 或 `--instance`）并用 yarn/npm 安装适配器，最后后台启动桥，日志在 `~/Tools/douyin-data/bridge.log`。

```bash
bash deploy/setup.sh --engine ~/Tools/astrbot_plugin_douyin_dm   # 指定引擎
bash deploy/start_bridge.sh        # 单独启动
bash deploy/diagnose.sh            # 环境体检
```

- 没有桌面（无 `DISPLAY`）会自动切无窗口运行；首次扫码建议在有桌面的机器上完成，之后可复制 `browser_profile` 复用登录态。
- systemd 常驻示例见 [deploy/部署手册.md](./deploy/部署手册.md)。

## 适配器配置

```yaml
plugins:
  adapter-douyin-dm:
    endpoint: http://127.0.0.1:8788
    tokenFile: D:/Tools/douyin-data/bridge-token
    selfId: ''
    allowGroups: true
    groupAsDirect: true
    groupRequireMention: false
```

令牌由桥自动生成并写入 `bridge-token`，**不要把 token 直接写进配置**。完整字段和排障见 [deploy/部署手册.md](./deploy/部署手册.md)。

## 功能说明

### 多会话与绑定

已绑定会话以卡片列出，每张卡片可“切换”当前浏览器会话或“取消绑定”（取消最后一个会自动暂停监听）。还有“浏览可绑定会话”页面，直接读取抖音消息列表点选绑定。同名会话请填会话 ID。

### AI 接管方式

- **自动（默认）**：有人格/剧本且模型可用时由桥生成回复；没有配置时交给 HDSI。
- **始终 HDSI**：桥不生成内容，全部交给 HDSI，不填人格剧本也能用。
- **始终桥**：不填人格/剧本也可用通用人设生成，需要模型可用。

### 自动刷视频 / 关注博主 / 分享

- 按间隔刷推荐流，读作品正文与视频转写，由 AI 判断 `comment` / `share` / `none`；
- 填博主主页 `https://www.douyin.com/user/...`，定时读取主页作品，只处理没处理过的新作品；
- 公开评论需额外开启“允许 AI 自主发表公开评论”，正文 1～200 字；
- 对方发来视频/分享链接时，桥先读完整画面并转写，把 `[视频内容]` 附在同一条入站消息里。

### 评论区嵌套回复

填作品链接 + 目标评论正文 + 回复正文，桥会点开目标评论的“回复”再提交；定位失败不会乱发。

### 浏览器资源

默认低内存模式：`--disable-gpu`、关闭扩展/同步/崩溃上报、`--renderer-process-limit=2`、窗口 960×720，启动后关掉多余标签页。可在设置页改窗口尺寸、指定浏览器程序（如更小的 Chromium 便携版）、登录后开无窗口。

## 开发与测试

```bash
# 桥：核心 + HTTP 路由单元测试（不需要 Playwright / 真实抖音）
python3 -m unittest discover -s bridge/tests -p 'test_*.py'

# 适配器：编译 + 假桥端到端
cd packages/koishi-plugin-adapter-douyin-dm && npm install && npm run build && node test/e2e.cjs

# 可选：真实 FastAPI 桥 + 编译后适配器跨语言联调
python3 bridge/tests/cross_check/run_cross_check.py
```

打适配器包：

```bash
cd packages/koishi-plugin-adapter-douyin-dm && npm pack --pack-destination ../../release
```

## 交流反馈

- QQ：**2795960185**（问题反馈、部署协助；请附 `deploy/诊断.bat` 或 `deploy/diagnose.sh` 的输出）
- Issues：<https://github.com/Anontaion/douyin-hdsi/issues>

## 注意与风险

- 公开评论、自动分享属于高风险自动化，默认关闭；启用前确认账号可承受风控。
- 同一抖音账号不要同时跑 AstrBot 插件和本桥，会互相抢浏览器会话。
- 桥只监听 `127.0.0.1` 并要求 Bearer Token，**不要暴露到公网**。
- 网页自动化本身违反平台体验规范，存在限流/封号风险，请保持人类节奏使用。
- `douyin-data/` 内含登录态与消息库，已被 `.gitignore` 排除，**不要提交**。

## 许可

本项目自身代码为 MIT，见 [LICENSE](./LICENSE)。运行时依赖的第三方项目与许可见 [NOTICE.md](./NOTICE.md)：

- [astrbot_plugin_douyin_dm](https://github.com/lxy005tt-collab/astrbot_plugin_douyin_dm)（MIT）：浏览器层
- [HDS Interlude](https://gitee.com/MomoiCore/hds-interlude)（AGPL-3.0）：本项目不复制、不修改其源码

本项目与抖音、字节跳动无关联，仅供学习与个人研究使用。
