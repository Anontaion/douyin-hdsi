# 抖音私信伴生桥

`koishi_bridge.py` 把 [astrbot_plugin_douyin_dm](https://github.com/lxy005tt-collab/astrbot_plugin_douyin_dm)
的浏览器层（`mimi_douyin`）包装成一个只监听本机的 HTTP 服务，供 Koishi 适配器使用。

它**不**运行 mimi_douyin 自带的 LLM 监听/自动回复；只做：

1. 轮询已绑定的私信/群聊，把新消息入队；
2. 长轮询交给 Koishi；
3. 接收 Koishi 的文本并调用浏览器发送，如实回报 `sent` / `unknown`。

## 依赖

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python koishi_bridge.py --engine /path/to/astrbot_plugin_douyin_dm --data-dir ./douyin-data --install-deps
```

`--install-deps` 会把 Playwright 安装到数据目录，并用系统 Edge/Chrome/Chromium；没有系统浏览器时才下载 Chromium。

还需要一份 `mimi_douyin` 源码（只取它的包，不需要安装 AstrBot）：

```bash
git clone https://github.com/lxy005tt-collab/astrbot_plugin_douyin_dm.git
```

## 启动

```bash
python koishi_bridge.py \
  --engine /path/to/astrbot_plugin_douyin_dm \
  --data-dir ./douyin-data \
  --port 8788 --setup
```

`--setup` 会自动打开 `http://127.0.0.1:8788/setup?token=...`，登录/绑定/开始监听都在网页上点。

参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `--engine` | `$MIMI_DOUYIN_PATH` | `mimi_douyin` 源码目录 |
| `--data-dir` | `./douyin-data` | Ledger、token、浏览器 profile；**不要**与 AstrBot 插件共用 |
| `--host` | `127.0.0.1` | 只允许回环 |
| `--port` | `8788` | HTTP 端口 |
| `--token` | `$DOUYIN_BRIDGE_TOKEN` | 留空则从 `data-dir/bridge-token` 读取或生成 |
| `--poll-seconds` | 0 | 覆盖轮询间隔；0 表示沿用 mimi_douyin 配置 |
| `--install-deps` | — | 安装/检测 Playwright 与浏览器后退出 |
| `--diagnose` | — | 只打印依赖体检 JSON 后退出 |
| `--setup` | — | 启动后自动打开本机设置页 |

## 首次使用

启动时加 `--setup`，在自动打开的页面里按顺序点：

1. 打开抖音窗口 → 扫码登录；
2. 进入「消息」→ 打开目标私信；
3. 绑定当前会话（私信或群聊）；
4. 开始监听。

绑定当前会话只记录历史、建立基线；`start` 后才收新消息，且不回放旧未读。页面会实时显示状态和错误。

## 测试（不需要抖音 / Playwright）

```bash
python3 -m unittest discover -s tests -v
```

覆盖：prime 基线、空会话首条消息、游标语义、发送成功、unknown 去重、超长拒绝、未监听拒绝、群聊拒绝；以及 HTTP 鉴权/控制/收发路由。

## 安全

- 只允许 `127.0.0.1/::1`；非回环 403。
- 所有接口要求 Bearer Token；token 文件权限 0600。
- 不要把端口映射到公网。
- 同一抖音账号不要同时跑 AstrBot 插件与本桥。


## 刷视频 / 作品评论 / 群聊

设置页有“刷视频 / 作品评论”卡片；API 对应 `POST /v1/explore`、`POST /v1/comment`。
群聊直接在专用窗口打开群聊后点“绑定当前会话”，`status.peers[].type` 会显示 `group`。
适配器默认 `groupAsDirect=true`，把群聊按 DIRECT 派发给 HDSI，并在消息前加 `[群成员 名字]`。

嵌套评论回复：`POST /v1/reply`，JSON `{"url":"...","target":"目标评论文本","text":"1~200字"}`。
桥启动时会自动给引擎的 `worker.mjs` 打 `reply_comment` 补丁（备份 `.bak-reply-comment`）。

AI 自主接管在设置页配置，使用 `config.json` 里的 `api_base/api_key/model`，
按 `autonomy_interval_minutes` 在已绑定会话间轮转；默认关闭。

群聊人格回复：设置页“群聊也按此人格/剧本自动回复”默认勾选，但人格/剧本都为空时不生效，群聊仍走 HDSI。
填写后桥按 `koishi_autonomy_persona` / `koishi_autonomy_script` 回复群消息，并通过 `/v1/status.groupAiEnabled` 告诉适配器不要再把群聊交给 HDSI。
