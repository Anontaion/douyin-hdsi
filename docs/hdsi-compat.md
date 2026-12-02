# HDS Interlude 兼容性逐项核对

本文按 HDSI 的实际函数行为核对 `platform=douyin` 会话。结论：**核心无需改动**，只有少数 QQ 专属能力按设计跳过。

## 1. 入口与授权

### `ctx.middleware`（src/index.ts）

```ts
ctx.middleware(async (session, next) => {
  if (!session.isDirect) return next()        // 群聊走另一条
  if (!config.runtime.captureDirectMessages) return next()
  ...
})
```

- 不按平台过滤，任意 Koishi 适配器的私聊都会进入。
- 依赖 `session.isDirect === true`。适配器把 `channel.type` 设为 `Universal.Channel.Type.DIRECT`，成立。

### `InboundGate.receive()`（src/inbound-gate.ts）

- 去重键包含 `platform:selfId:userId:messageId`，抖音三个 ID 都稳定。
- `canHandleSession()` 不通过则丢弃。见下。

### `InterludeService.canHandleSession()`（src/service.ts）

```ts
canHandleSession(session) {
  if (!isOneBotPlatform(session.platform)) return true
  ... onebot 白名单 ...
}
```

- `isOneBotPlatform('douyin') === false` → 直接 `true`。
- **影响**：HDSI 的 OneBot 白名单对抖音不生效。授权边界必须由桥/适配器承担：
  - 桥：`binding + private_whitelist`，空白名单 = 全部拒绝；
  - 适配器：`allowedPeers` 可选追加。
- `ignoreSelfMessages` 同样只在 onebot 分支生效；适配器不会把机器人自己的消息派发进来（`Ledger.observe` 只保留 `sender=peer`）。

### `canHandleGroupSession()`（src/service.ts）

```ts
if (!isOneBotPlatform(session.platform)) return false
```

- 抖音群会话一律不处理。桥侧也直接拒绝 `conversation_type=group`，双保险。

## 2. 故事与参与者

### `findStory()`（src/service.ts）

- `sharedStory.enabled = false`：故事 ID 为 `<platform>:<selfId>:<userId>`，每个抖音会话一条独立故事。
- `sharedStory.enabled = true`：优先 `storyIdForCharacter('douyin', selfId)` = `character:douyin:<selfId>`；若不存在而库里已有其他平台的主剧本，会挂到那条已激活的主剧本（HDSI 的多通道单故事设计）。
- 账号 ID 使用 `self_user_id`（纯数字），不会和 QQ 号冲突。

### `ensureParticipant()` / `registerParticipantUserEndpointRow()`

- 参与者 ID：`douyin:<selfId>:<peerKey>`。
- `normalizeAccountId()`（src/platform/identity.ts）只剥离 `private/user/onebot/napcat/qq` 前缀，**不会**破坏 `private:...` 形式的 peerKey（它本来就是 HDSI 的私聊寻址格式）。
- `deriveParticipantUserEndpoint()` 会把 `channelKind` 写成 `'qq'`（该字段默认值），但平台字段是 `douyin`，端点按 `platform + selfId` 寻址；不会因此走 OneBot 发送。
- `endpointAccountKey('douyin', id)` = `douyin:<id>`，与 QQ 的 `onebot:<qq>` 隔离。

## 3. 出站投递

### 即时回复：`session.send()`

- → `bot.sendMessage(session.channelId, fragment)`。
- 适配器 channelId 为 `private:<peerKey>`，发送时剥前缀，桥按 `peerKey` 校验当前会话。

### 延迟/分段/补偿：`bot.sendMessage(privateDeliveryChannelId(...))`

`privateDeliveryChannelId()`（src/session-platform.ts）：

```ts
const existing = channelId
if (/^(?:private|user):/i.test(existing)) return existing  // 抖音命中这里
if (isOneBotPlatform(platform)) return `private:${userId}`
if (/^(?:group|guild):/i.test(existing)) return userId
return existing || userId
```

- 抖音会话的 `client.channelId` 是 `private:<peerKey>`，原样保留。
- 适配器 `sendMessage()` 收到 `private:` 前缀会剥掉，桥正常发送。

### 端点门控

- `isEndpointDeliverable()`：非 QQ 通道的可投递状态 TTL 为 **24 小时**（`ENDPOINT_DELIVERABLE_TTL_MS`）。
  - 首次 `fresh-start` 允许探测，所以第一次回复不会被卡。
  - 连续 24 小时没有任何成功收发后，后台主动联系会被门控拦下，等一次新的入站/出站刷新。
- 入站 `stateAfterInbound()` 会把 `connection.online=true`、`deliverable.allowed=true`。
- 适配器保持 `bot.status = ONLINE`，`syncCurrentBotConnections` 会记录连接在线。

### 主动联系

- `allowProactiveMessages` 与 Agency/Urge 决定「想不想主动说」。
- 投递路径与普通回复一致；前提是桥在 `listening` 且专用窗口停在目标会话。

## 4. 按设计跳过的能力

| 能力 | 原因 |
|---|---|
| OneBot 白名单 | 非 onebot |
| 群聊规则/群意愿 | `canHandleGroupSession` 对非 onebot 返回 false |
| CQ 图片/语音/合并转发 | 抖音没有这些消息元素；图片走 `<img src>` 视觉通道 |
| `get_image` / `get_record` / `get_forward_msg` | 仅 onebot bot 支持；抖音适配器不实现 |
| 离线补拉 | 抖音私信页面没有可靠的离线队列；桥用 `prime` 建立基线，不补旧消息 |
| `desktop-bridge` | typ-0 Electron worker 的 `process.send` IPC，不适用于外部 Koishi |

## 5. 管理命令与权限

- `requireManager()` 比较 `sharedStory.managerAccounts` 与 `normalizeAccountId(session.userId)`。
- 抖音的 `session.userId` 是桥的 `peerKey`（hash，可能带 `private:` 前缀）。
- `managerAccounts` 留空：所有已授权会话都能执行管理命令。
- 要收紧：把 `/v1/status` 里的 `peer.key` 填进 `managerAccounts`，或用适配器 `allowedPeers` 限定。

## 6. 可选的上游增强（非必需）

如果希望 Console 里也能按抖音账号配置白名单，可以在 HDSI 中把 `config.onebot` 的白名单语义抽成通用的「平台账号控制」。这会改 Console schema 与 `canHandleSession`，属于产品功能扩展；本方案不依赖它，以免升级冲突。
