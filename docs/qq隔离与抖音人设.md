# 抖音与 QQ 的隔离边界

## 结论先说

HDSI rc60 的运行时是**一个 Koishi 实例一个活动主剧本**。这不是桥或适配器能改的：

- 抖音会话可以进入 HDSI，但和 QQ 共享同一个 `story`、同一个角色人设；
- 单实例里**没有**“给抖音单独指定另一个剧本/人设”的配置项；
- 桥的设置页只能控制抖音私信窗口、绑定、轮询和发送，不能修改 HDSI 的剧本数据。

因此分两层处理：

## 1. 单实例：先做到“互不投递、互不读原文”

在 HDSI Console 里设置：

```yaml
sharedStory:
  shareParticipantDetails: false   # 不把别人的原始聊天塞进当前私聊
  participantContextLimit: 1      # 最多带 1 个其他人的摘要
  allowCrossConversationMessages: false
  maxCrossConversationActions: 0

runtime:
  allowProactiveMessages: false   # 抖音消息不触发主动找 QQ 用户
```

效果：

- 抖音的原始聊天记录不会进入 QQ 私聊的 prompt（HDSI 会按 participant 过滤）；
- HDSI 不会因为抖音回合向 QQ 或其他人主动投递；
- 但**角色人设仍然是同一个**，长期事实（fact）也是全局的；这不是完全独立的故事。

## 2. 真正独立剧本/人设：第二个 Koishi 实例

HDSI 的架构文档明确：单进程内故事队列串行；多实例部署必须使用独立数据库，不能共享同一个库。要做“抖音一套人设、QQ 另一套人设”，正确做法是：

1. 在 Koishi Desktop 里新建一个实例，例如 `douyin`；
2. 新实例只装 HDSI + `adapter-douyin-dm`，不要装 QQ/NapCat 适配器；
3. 新实例的 HDSI `storyDefaults` 配成抖音专用人设；
4. 新实例的适配器填同一个桥地址和 tokenFile；
5. **主 QQ 实例里停用 `adapter-douyin-dm`**，否则两个实例会同时消费桥的 inbox、重复回复；
6. 两个实例各用自己的数据库目录，桥仍然只有一个。

这样抖音和 QQ 是两个独立 HDSI 进程、两个独立故事库，回复不会互相影响，抖音也能走自己的剧本人设。

> 注意：不要让两个实例共用同一个 SQLite 数据库；HDSI 没有跨进程锁，会写坏故事状态。
