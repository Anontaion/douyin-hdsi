# koishi-plugin-adapter-douyin-dm

把抖音私信桥接成 Koishi 会话（`platform = douyin`），供 HDS Interlude 等
Koishi 插件直接使用。需要配合 [`bridge/koishi_bridge.py`](../../bridge/koishi_bridge.py)。

## 配置

| 字段 | 默认 | 说明 |
|---|---|---|
| `endpoint` | `http://127.0.0.1:8788` | 伴生桥地址 |
| `token` | 空 | 伴生桥令牌；留空从 `tokenFile` 读取 |
| `tokenFile` | 空 | `douyin-data/bridge-token` 的路径，推荐 |
| `selfId` | 空 | 留空自动使用桥返回的 `accountId` |
| `pollTimeout` | 20 | 长轮询秒数（1–60） |
| `allowedPeers` | `[]` | 额外白名单；空表示信任桥侧白名单 |
| `retryInterval` | 2000 | 桥不可用时重试间隔（毫秒） |
| `sendTimeout` | 30 | 单条发送等待秒数 |
| `failureLimit` | 5 | 连续失败多少次后停止检测；修好桥后重启插件 |
| `logContent` | `true` | 控制台输出“来自抖音”聊天日志 |
| `logContentLimit` | 300 | 每条日志最多字数 |
| `allowGroups` | `true` | 接入抖音群聊 |
| `groupAsDirect` | `true` | 群聊伪装成 DIRECT 交给 HDSI（HDSI 不支持非 OneBot 群聊） |
| `groupRequireMention` | `false` | 群聊只处理 @机器人 的消息 |

```yaml
plugins:
  adapter-douyin-dm:
    endpoint: http://127.0.0.1:8788
    tokenFile: D:/Tools/douyin-data/bridge-token
```

## 行为

- 启动后创建 `Bot(platform='douyin', selfId=accountId)`，状态 `ONLINE`。
- 标准 Koishi `Adapter` / `Bot` 生命周期：`ready` 启动、`dispose` 停止；桥不可用时按 `retryInterval` 重试。
- 长轮询 `/v1/inbox`，连续失败达到 `failureLimit` 会停止检测并把 Bot 标为离线；
  修好桥后重启插件即可重连，不会无限刷重试日志。
- 入站内容默认以 `来自抖音 [对方名] 内容` 写入 Koishi 控制台日志。
- 每条消息：
  - `channelId = private:<peerKey>`
  - `userId = peerKey`
  - `messageId = 桥的 native id/指纹`
  - `content` = 转义后的文本 + `<img src="...">`（真实图片进 HDSI 视觉通道；
    用户自己输入的 `<img>` 会被转义成文本，不会被当成图片元素）
  - `isDirect = true`
- `sendMessage()`：
  - 把 fragment 降级成纯文本（`text` 元素、`br` 换行；图片/表情忽略）
  - `POST /v1/send`
  - `sent` → 返回回执 id
  - `unknown` → 抛 `transportTimeout` 错误，让宿主记 pending、不盲目重发
  - 409 duplicate → 按已投递处理

## 限制

- 群聊默认接入，并以 `private:<群 key>` 的 DIRECT 会话交给 HDSI；内容会加 `[群成员 名字]` 前缀。
  这是为了绕过 HDSI “非 OneBot 群聊不处理”的限制，不是原生群聊语义。
- 群聊回复发回同一个群；`groupAsDirect=false` 时只派发GROUP会话，HDSI 不会回复。
- 只发送文本；空文本（例如仅有引用元素）返回 `[]`，由宿主记录失败。
- 单条上限 2000 字，超出桥返回 413。
- 依赖桥的绑定与白名单；适配器本身不做抖音登录。

## 测试

```bash
npm install
npm run build
node test/e2e.cjs
```

`test/e2e.cjs` 会启动一个本地假桥，断言：入站派发字段、`session.send` 回写、
unknown → `transportTimeout`。
