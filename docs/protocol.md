# 伴生桥 HTTP 协议

- 地址：`127.0.0.1:<port>`，默认 `8788`
- 鉴权：`Authorization: Bearer <bridge-token>`
- 只接受回环来源；非回环直接 403
- 请求/响应均为 JSON

统一响应：

```json
{ "ok": true, "data": { ... } }
```

```json
{ "ok": false, "error": { "code": "not-listening", "message": "……" } }
```

## GET /v1/health

存活探针，也需令牌。

## GET /v1/status

```json
{
  "state": "listening",          // paused | bound | listening | needs_attention
  "listening": true,
  "bound": true,
  "accountId": "123456789",
  "peer": { "key": "private:...", "name": "对方昵称" },
  "seq": 42,                     // 已产出的最新游标
  "lastError": "",
  "browserRunning": true,
  "queue": 0,
  "inboxCalls": 3
}
```

## GET /v1/inbox?after=<seq>&timeout=<秒>

长轮询。`after=0` 表示「从现在开始」；若客户端丢了游标，以 `/status` 的 `seq` 为准。

```json
{
  "next": 43,
  "items": [
    {
      "seq": 43,
      "id": "native-id 或指纹",
      "peerKey": "private:...",
      "peerName": "对方昵称",
      "senderName": "对方昵称",
      "kind": "text",        // text | image | video | ...
      "text": "在吗",
      "images": ["https://..."],
      "occurredAt": "2026-11-18T02:00:00Z",
      "selfId": "123456789"
    }
  ]
}
```

`timeout` 上限 60 秒。没有新消息时返回 `items: []`、`next = after`。

## POST /v1/send

```json
{ "peerKey": "private:...", "text": "收到，我在" }
```

```json
{ "state": "sent", "deduped": false, "receipt": { "state": "sent", "id": "..." } }
```

- `sent`：确认发出。
- `unknown`：请求已提交但没拿到回执（浏览器超时/页面切换）。**不要直接重试**；桥会在 10 分钟内拒绝同一 `peerKey + 文本` 的二次点击，并把上一次的回执原样返回（`deduped: true`）。
- 文本超过 2000 字返回 413 `text-too-long`。
- 桥未 `start` 时返回 409 `not-listening`。
- 当前打开的会话与 `peerKey` 不一致返回 409 `peer-mismatch`。

## POST /v1/control

```json
{ "action": "open" | "current" | "bind" | "start" | "pause" }
```

| action | 行为 |
|---|---|
| `open` | 启动/唤起专用浏览器窗口（持久化 profile） |
| `current` | 返回当前页面识别到的会话与方向证据，不改变状态 |
| `bind` | 把当前私信写入 binding 与 `private_whitelist`；建立消息基线 |
| `start` | 校验绑定与方向后开始监听；`prime=1`，不回放旧消息 |
| `pause` | 停止入站轮询，保留绑定 |

## 错误码

| code | HTTP | 含义 |
|---|---|---|
| `unauthorized` | 401 | 令牌错误 |
| `local-only` | 403 | 非本机访问 |
| `not-ready` | 409 | 页面未就绪 / 未识别会话 |
| `not-listening` | 409 | 未 start |
| `peer-mismatch` | 409 | 目标会话与当前页面不一致 |
| `text-too-long` | 413 | 超过 2000 字 |
| `duplicate` | 409 | 同一 job 重复提交 |
| `unknown-action` | 404 | 不支持的控制动作 |

## 游标与重启

- `seq` 持久化在 Ledger（`koishi:seq`）。
- 桥重启不会回放已产出的消息；Koishi 侧还有 `messageId` 去重兜底。
- 绑定前的历史不会被补发（`prime` 语义）。


## 6. 刷视频 / 作品评论

- `POST /v1/explore`，JSON `{"url": ""}`：空 URL 走推荐页随机刷一条，填 URL 读取指定作品。
- `POST /v1/comment`，JSON `{"url": "https://www.douyin.com/video/<id>", "text": "1~200字"}`：在作品下发表顶层公开评论。
- 设置页对应表单：`POST /setup/explore`、`POST /setup/comment`（token 在 query）。
- 群聊会话与私聊使用同一套 peer 结构，`peers[].type` 为 `"group"`；适配器默认把群聊按 DIRECT 派发，以绕过 HDSI 只处理 DIRECT 的限制。

## 7. 嵌套回复与 AI 自主接管

- `POST /v1/reply`，JSON `{"url": "...", "target": "目标评论正文", "text": "1~200字"}`：点目标评论下的“回复”后提交。
- 设置页 `POST /setup/reply`、`POST /setup/ai`、`POST /setup/activity`、`POST /setup/bind-match`（token 在 query）。
- `GET /v1/conversations`：列出抖音消息列表会话（昵称、conversation_id、类型、profile link）。
- `POST /v1/bind-match`，JSON `{"query": "昵称/会话ID/群名"}`：唯一匹配后切换并绑定，多个匹配返回 409。
- `POST /v1/unbind`，JSON `{"peerKey": "..."}`：取消一个已绑定会话；取消最后一个会自动暂停监听。
- `POST /v1/switch`，JSON `{"peerKey": "..."}`：只切换当前浏览器会话，不改绑定列表。
- 设置页对应 `POST /setup/unbind`、`POST /setup/switch`、`GET /setup/conversations`（可绑定会话可视化页）、`POST /setup/diy`（轮询间隔等）。
- AI 自主接管由桥自己的 `api_base/api_key/model` 驱动，按 `autonomy_interval_minutes` 在已绑定会话间轮转；
  只允许 `message` / `comment` / `none`，评论需要 `allow_public_comments=true`，默认关闭。

## 8. 群聊人格回复

桥状态 `/v1/status` 新增 `groupAiEnabled`，并受 `takeover_mode` 控制：
- `auto`（默认）：`group_persona_reply=true` 且人格/剧本非空、`api_base` 与 `model` 已配置时为 true；都没配置时为 false，群聊回退 HDSI。
- `hdsi`：始终 false，完全交给 HDSI。
- `bridge`：只要模型可用即为 true，不填人格/剧本时用通用人设。
适配器看到该字段后，不再把群聊消息交给 HDSI，而由桥用同一套人格/剧本生成回复并直接发回群。
可选 `group_persona_require_mention=true` 只回复 @ 机器人的群消息；适配器的 `groupRequireMention` 建议同步设置。
