/**
 * koishi-plugin-adapter-douyin-dm
 *
 * 把「抖音私信」桥成本地 HTTP 服务（douyin-hdsi/bridge/koishi_bridge.py），
 * 本插件把该服务的入站消息翻译成 Koishi 会话，并把 Koishi 的出站文本写回服务。
 *
 * 设计要点：
 * 1. 平台名固定为 `douyin`。HDS Interlude 的私聊中间件对所有平台生效，
 *    `canHandleSession()` 只对 onebot 家族做白名单，因此抖音会话会直接进入
 *    HDSI 的叙事管线；授权边界由桥的白名单（binding + private_whitelist）承担。
 * 2. 不伪造 OneBot。群聊、CQ 码、合并转发、SILK 语音等 QQ 语义在这里都不存在，
 *    与其伪装成 OneBot 让 HDSI 走 QQ 分支，不如提供一个诚实的原生会话。
 * 3. 私聊 channelId 统一为 `private:<peerKey>`，与 HDSI 的
 *    `privateDeliveryChannelId()` 约定一致；发送时再剥掉前缀。
 * 4. 出站结果未知时抛出带 `transportTimeout` 标记的错误，让 HDSI 的投递账本
 *    记 pending（结果未知、不盲目重发），而不是当作确定失败立刻重试。
 */
import { Adapter, Bot, Context, Schema } from 'koishi';
import type { Fragment } from 'koishi';
export declare const name = "adapter-douyin-dm";
export interface Config {
    /** 伴生桥地址，只监听回环地址。 */
    endpoint: string;
    /** 伴生桥令牌（bridge 数据目录下 bridge-token 文件内容）。 */
    token: string;
    /** 令牌文件路径；token 留空时从这里读取，避免把密钥粘进配置。 */
    tokenFile: string;
    /** 机器人抖音账号 ID。留空时使用桥返回的 accountId。 */
    selfId: string;
    /** 长轮询等待秒数。 */
    pollTimeout: number;
    /** 额外白名单（桥已有一层白名单，这里为空表示不追加限制）。 */
    allowedPeers: string[];
    /** 重连间隔（毫秒）。 */
    retryInterval: number;
    /** 每次发送等待桥返回的秒数。 */
    sendTimeout: number;
    /** 连续失败多少次后停止检测（桥修好后重启插件）。 */
    failureLimit: number;
    /** 是否把抖音聊天内容写到 Koishi 控制台日志。 */
    logContent: boolean;
    /** 控制台日志里每条聊天内容最多保留多少字。 */
    logContentLimit: number;
    /** 是否接入抖音群聊。 */
    allowGroups: boolean;
    /** 群聊是否伪装成 DIRECT 会话交给 HDSI 处理（HDSI 不支持非 OneBot 群聊）。 */
    groupAsDirect: boolean;
    /** 群聊是否只处理 @ 机器人 的消息。 */
    groupRequireMention: boolean;
    /** 单条发送的最大字数；超过会按段落自动分条，0 表示不分条。 */
    maxTextLength: number;
    /** 桥状态（群聊是否由桥接管）的刷新间隔，毫秒。 */
    statusInterval: number;
    /** 把图片消息降级成 [图片] + 链接文本。 */
    sendImageLinks: boolean;
    /** 长文本分条之间的间隔，毫秒。 */
    chunkDelay: number;
}
export declare const Config: Schema<Config>;
declare class DouyinBot extends Bot<any, Config> {
    constructor(ctx: any, config: Config, adapter: DouyinAdapter);
    private call;
    sendMessage(channelId: string, content: Fragment): Promise<string[]>;
    sendPrivateMessage(userId: string, content: Fragment, guildId?: string, options?: any): Promise<string[]>;
}
declare class DouyinAdapter extends Adapter<any, DouyinBot> {
    static reusable: boolean;
    readonly config: Config;
    private readonly bot;
    private running;
    private cursor;
    private failures;
    private groupAiEnabled;
    private lastStatusAt;
    private loopTask?;
    private readonly logger;
    constructor(ctx: any, config: Config);
    /** 令牌文件被桥重新生成后（401），重新读取一次再重试。 */
    reloadToken(): boolean;
    private request;
    private requestOnce;
    private applyStatus;
    private bootstrap;
    start(): void;
    stop(): void;
    private loop;
    private dispatch;
}
export declare function apply(ctx: Context, config: Config): void;
export { DouyinAdapter, DouyinBot };
