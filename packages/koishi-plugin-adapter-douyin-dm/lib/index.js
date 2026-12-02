"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.DouyinBot = exports.DouyinAdapter = exports.Config = exports.name = void 0;
exports.apply = apply;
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
const koishi_1 = require("koishi");
const node_fs_1 = require("node:fs");
const node_path_1 = require("node:path");
exports.name = 'adapter-douyin-dm';
exports.Config = koishi_1.Schema.object({
    endpoint: koishi_1.Schema.string().default('http://127.0.0.1:8788')
        .description('抖音伴生桥地址（默认本机 8788 端口，桥只允许回环访问）。'),
    token: koishi_1.Schema.string().role('secret').default('')
        .description('伴生桥令牌。首次启动桥会生成 data/bridge-token，可留空并用 tokenFile 读取。'),
    tokenFile: koishi_1.Schema.string().default('')
        .description('bridge-token 文件路径。token 留空时使用；例如 D:/Tools/douyin-data/bridge-token。'),
    selfId: koishi_1.Schema.string().default('')
        .description('机器人抖音账号 ID。留空时使用桥 /v1/status 返回的 accountId。'),
    pollTimeout: koishi_1.Schema.natural().default(20).min(1).max(60)
        .description('长轮询等待秒数。桥有新消息会立即返回。'),
    allowedPeers: koishi_1.Schema.array(String).default([])
        .description('额外会话白名单（peerKey）。留空表示信任桥侧白名单。'),
    retryInterval: koishi_1.Schema.natural().default(2000).min(500).max(60000)
        .description('桥不可用时的重试间隔（毫秒）。'),
    sendTimeout: koishi_1.Schema.natural().default(30).min(5).max(120)
        .description('单条消息发送等待秒数。超时按“结果未知”处理，不自动重发。'),
    failureLimit: koishi_1.Schema.natural().default(5).min(1).max(100)
        .description('连续失败多少次后停止检测。桥修好后重启插件即可重新连接。'),
    logContent: koishi_1.Schema.boolean().default(true)
        .description('把抖音私聊内容写到 Koishi 控制台日志，并标注“来自抖音”。'),
    logContentLimit: koishi_1.Schema.natural().default(300).min(20).max(2000)
        .description('控制台日志里每条聊天内容最多保留多少字。'),
    allowGroups: koishi_1.Schema.boolean().default(true)
        .description('接入抖音群聊；群聊消息会以群名/成员名标注，回复发回同一个群。'),
    groupAsDirect: koishi_1.Schema.boolean().default(true)
        .description('把群聊作为 DIRECT 会话交给 HDSI。HDSI 不支持非 OneBot 群聊，关闭后群消息只派发、不保证有回复。'),
    groupRequireMention: koishi_1.Schema.boolean().default(false)
        .description('群聊只处理 @机器人 的消息；默认 false 表示群内所有文本都进入叙事管线。'),
    maxTextLength: koishi_1.Schema.natural().default(1500).min(0).max(1900)
        .description('单条发送最大字数，超出按段落自动分条（抖音单条上限约 2000 字）。0 表示不分条。'),
    statusInterval: koishi_1.Schema.natural().default(5000).min(1000).max(60000)
        .description('刷新桥状态（群聊接管开关）的间隔，毫秒。'),
    sendImageLinks: koishi_1.Schema.boolean().default(false)
        .description('图片消息降级为“[图片] + 链接”文本；抖音私信暂不支持直接上传图片。'),
    chunkDelay: koishi_1.Schema.natural().default(300).min(0).max(5000)
        .description('长文本自动分条时每两条之间的间隔，毫秒；太短容易被判刷屏。'),
});
class BridgeError extends Error {
    status;
    code;
    constructor(status, code, message) {
        super(message);
        this.status = status;
        this.code = code;
        this.name = 'BridgeError';
    }
}
function elementText(element, out, images) {
    if (!element)
        return;
    const type = String(element.type ?? '');
    const attrs = element.attrs ?? {};
    if (type === 'text') {
        out.push(String(attrs.content ?? ''));
        return;
    }
    if (type === 'br') {
        out.push('\n');
        return;
    }
    if (type === 'img' || type === 'image') {
        const src = String(attrs.src ?? attrs.url ?? '');
        if (src)
            images.push(src);
        out.push('[图片]');
        return;
    }
    if (type === 'at') {
        const name = String(attrs.name ?? attrs.id ?? '');
        if (name)
            out.push('@' + name);
        return;
    }
    if (type === 'quote') {
        out.push('[引用]');
        return;
    }
    if (type === 'face' || type === 'mface') {
        out.push('[表情]');
        return;
    }
    for (const child of element.children ?? [])
        elementText(child, out, images);
}
/** 把 Koishi fragment 降级成抖音私信可发送的纯文本，并收集图片链接。 */
function fragmentToText(content, imageLinks = false) {
    const out = [];
    const images = [];
    for (const element of koishi_1.h.normalize(content))
        elementText(element, out, images);
    if (imageLinks) {
        for (const src of images)
            if (src.startsWith('http'))
                out.push(' ' + src);
    }
    return out.join('')
        .replace(/\u200b/g, '')
        .replace(/[ \t]+\n/g, '\n')
        .replace(/\n{3,}/g, '\n\n')
        .trim();
}
/** 按段落/句号切分长文本，避免撞上抖音单条字数上限。 */
function splitText(text, limit) {
    if (!limit || text.length <= limit)
        return [text];
    const chunks = [];
    let rest = text.trim();
    while (rest.length > limit) {
        let cut = rest.lastIndexOf('\n', limit);
        if (cut < limit * 0.4)
            cut = rest.lastIndexOf('。', limit);
        if (cut < limit * 0.4)
            cut = rest.lastIndexOf('，', limit);
        if (cut < limit * 0.4)
            cut = limit;
        const head = rest.slice(0, cut).trim();
        if (head)
            chunks.push(head);
        rest = rest.slice(cut).trim();
    }
    if (rest)
        chunks.push(rest);
    return chunks;
}
/** 用户文本按 XML 文本节点转义，避免 `1 < 2` 或 `<img src=...>` 被 h.parse 当成元素。 */
function escapeText(value) {
    return value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
function escapeXml(value) {
    return value.replace(/[&<>"']/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
}
/** 入站文本 → HDSI 可识别的 session.content。图片以 <img src> 形式附带，
 *  HDSI 的 extractSessionImageSources 会把它当作当前事件的视觉输入。 */
function composeInboundContent(item) {
    const parts = [];
    const text = String(item.text ?? '').trim();
    if (text)
        parts.push(escapeText(text));
    for (const image of item.images ?? []) {
        const url = String(image ?? '').trim();
        if (!url)
            continue;
        parts.push(`<img src="${escapeXml(url)}"/>`);
    }
    if (!parts.length && item.kind === 'video')
        parts.push('[视频]');
    return parts.join('');
}
class DouyinBot extends koishi_1.Bot {
    constructor(ctx, config, adapter) {
        super(ctx, config, 'douyin');
        this.selfId = config.selfId || 'douyin';
        this.hidden = false;
        this.adapter = adapter;
        this.status = 2 /* Universal.Status.CONNECT */;
    }
    async call(path, init = {}, timeoutMs = this.config.sendTimeout * 1000) {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeoutMs);
        try {
            const response = await fetch(this.config.endpoint.replace(/\/+$/, '') + path, {
                ...init,
                headers: {
                    'content-type': 'application/json',
                    authorization: `Bearer ${this.config.token}`,
                    ...(init.headers ?? {}),
                },
                signal: controller.signal,
            });
            const payload = await response.json().catch(() => undefined);
            if (!response.ok || payload?.ok === false) {
                const code = payload?.error?.code ?? `http-${response.status}`;
                const message = payload?.error?.message ?? payload?.message ?? `桥返回 HTTP ${response.status}`;
                throw new BridgeError(response.status, String(code), String(message));
            }
            return (payload?.data ?? payload);
        }
        catch (error) {
            if (error?.status === 401 && this.adapter?.reloadToken?.()) {
                return await this.call(path, init, timeoutMs);
            }
            if (error?.name === 'AbortError') {
                const timeout = Object.assign(new Error(`timeout after ${timeoutMs}ms`), { transportTimeout: true });
                throw timeout;
            }
            throw error;
        }
        finally {
            clearTimeout(timer);
        }
    }
    async sendMessage(channelId, content) {
        const text = fragmentToText(content, this.config.sendImageLinks);
        if (!text) {
            this.logger?.warn?.('抖音私信：忽略空消息（只有引用/表情等不可发送元素） channel=%s', channelId);
            return [];
        }
        const peerKey = String(channelId ?? '').replace(/^(?:private|user|douyin|group):/i, '');
        if (!peerKey)
            throw new Error('抖音私信：缺少目标会话标识。');
        const chunks = splitText(text, this.config.maxTextLength);
        const ids = [];
        for (let index = 0; index < chunks.length; index += 1) {
            const chunk = chunks[index];
            let result;
            try {
                result = await this.call('/v1/send', {
                    method: 'POST',
                    body: JSON.stringify({ peerKey, text: chunk }),
                });
            }
            catch (error) {
                if (error?.status === 409) {
                    // 桥判定为重复发送（同 job+文本已提交）：按已投递处理，避免 HDSI 反复补偿。
                    this.logger?.debug?.('抖音私信：桥返回重复发送，按已投递处理 peer=%s', peerKey);
                    ids.push(`deduped:${peerKey}`);
                    continue;
                }
                throw error;
            }
            if (result?.state === 'unknown') {
                // 前面的分条已经发出，这里只能如实报“结果未知”，由 HDSI 补偿逻辑决定。
                const unknown = Object.assign(new Error('transport-timeout: douyin-send (结果未知，等待补偿重试)'), { transportTimeout: true });
                throw unknown;
            }
            if (result?.state !== 'sent') {
                throw new Error(`抖音私信发送未确认：${result?.state ?? 'unknown'}`);
            }
            ids.push(String(result?.receipt?.id ?? `sent:${Date.now()}:${index}`));
            if (index + 1 < chunks.length && this.config.chunkDelay > 0) {
                await new Promise(resolve => setTimeout(resolve, this.config.chunkDelay));
            }
        }
        if (chunks.length > 1) {
            this.logger?.debug?.('抖音私信：长文本已分 %d 条发送 peer=%s', chunks.length, peerKey);
        }
        return ids;
    }
    async sendPrivateMessage(userId, content, guildId, options) {
        return this.sendMessage(`private:${String(userId).replace(/^(?:private|user):/i, '')}`, content);
    }
}
exports.DouyinBot = DouyinBot;
class DouyinAdapter extends koishi_1.Adapter {
    static reusable = true;
    config;
    bot;
    running = false;
    cursor = 0;
    failures = 0;
    groupAiEnabled = false;
    lastStatusAt = 0;
    loopTask;
    logger;
    constructor(ctx, config) {
        super(ctx);
        this.config = config;
        this.logger = ctx.logger('adapter-douyin-dm');
        this.bot = new DouyinBot(ctx, config, this);
        this.bots.push(this.bot);
        this.bot.adapter = this;
        ctx.on('ready', () => this.start());
        ctx.on('dispose', () => this.stop());
        // Console 热加载：ready 已经发射过时，直接启动。
        if (ctx.lifecycle?.isActive) {
            ctx.setTimeout(() => this.start(), 0);
        }
    }
    /** 令牌文件被桥重新生成后（401），重新读取一次再重试。 */
    reloadToken() {
        const file = String(this.config.tokenFile ?? '').trim();
        if (!file)
            return false;
        try {
            const next = (0, node_fs_1.readFileSync)((0, node_path_1.resolve)(file), 'utf8').trim();
            if (!next || next === this.config.token)
                return false;
            this.config.token = next;
            this.bot.config.token = next;
            this.logger.info('抖音私信：已从 tokenFile 重新读取令牌（桥可能重启过）。');
            return true;
        }
        catch (error) {
            this.logger.warn('重新读取 tokenFile 失败：%s', error?.message ?? error);
            return false;
        }
    }
    async request(path, init = {}, timeoutMs = 60_000) {
        try {
            return await this.requestOnce(path, init, timeoutMs);
        }
        catch (error) {
            if (error?.status === 401 && this.reloadToken()) {
                return await this.requestOnce(path, init, timeoutMs);
            }
            throw error;
        }
    }
    async requestOnce(path, init = {}, timeoutMs = 60_000) {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeoutMs);
        try {
            const response = await fetch(this.config.endpoint.replace(/\/+$/, '') + path, {
                ...init,
                headers: {
                    'content-type': 'application/json',
                    authorization: `Bearer ${this.config.token}`,
                    ...(init.headers ?? {}),
                },
                signal: controller.signal,
            });
            const payload = await response.json().catch(() => undefined);
            if (!response.ok || payload?.ok === false) {
                const code = payload?.error?.code ?? `http-${response.status}`;
                const message = payload?.error?.message ?? `桥返回 HTTP ${response.status}`;
                throw new BridgeError(response.status, String(code), String(message));
            }
            return (payload?.data ?? payload);
        }
        finally {
            clearTimeout(timer);
        }
    }
    applyStatus(status, bootstrap = false) {
        if (!this.config.selfId && status.accountId) {
            this.bot.selfId = String(status.accountId);
        }
        // 只有首次 bootstrap 用状态里的 seq 作为起点；周期性刷新不能推进游标，
        // 否则会跳过还没来得及从 /v1/inbox 取走的新消息。
        if (bootstrap && typeof status.seq === 'number')
            this.cursor = Math.max(this.cursor, status.seq);
        const nextGroupAi = Boolean(status.groupAiEnabled);
        if (nextGroupAi !== this.groupAiEnabled) {
            this.logger.info(nextGroupAi
                ? '抖音群聊：检测到桥已配置人格/剧本，群聊改由桥接管，不再交给 HDSI。'
                : '抖音群聊：桥未配置人格/剧本，群聊回退给 HDSI。');
        }
        this.groupAiEnabled = nextGroupAi;
        this.lastStatusAt = Date.now();
    }
    async bootstrap() {
        const status = await this.request('/v1/status', {}, 10_000);
        this.applyStatus(status, true);
        return status;
    }
    start() {
        if (this.running)
            return;
        this.running = true;
        this.loopTask = this.loop();
    }
    stop() {
        this.running = false;
        this.loopTask = undefined;
        this.groupAiEnabled = false;
        this.bot.offline();
    }
    async loop() {
        let bootstrapped = false;
        while (this.running) {
            try {
                if (!bootstrapped) {
                    await this.bootstrap();
                    bootstrapped = true;
                    this.failures = 0;
                    this.bot.online();
                    this.logger.info('抖音私信适配器已连接桥 %s（accountId=%s）', this.config.endpoint, this.bot.selfId);
                }
                // 群聊是否由桥按人格/剧本接管可能随时在设置页变化；定期刷新，但刷新失败
                // 不算适配器连续失败，避免桥的短抖动导致整个适配器停摆。
                if (Date.now() - this.lastStatusAt > this.config.statusInterval) {
                    try {
                        this.applyStatus(await this.request('/v1/status', {}, 5_000));
                    }
                    catch (statusError) {
                        this.logger.debug('刷新桥状态失败：%s', statusError?.message ?? statusError);
                    }
                }
                const inbox = await this.request(`/v1/inbox?after=${this.cursor}&timeout=${this.config.pollTimeout}`, {}, (this.config.pollTimeout + 6) * 1000);
                this.failures = 0;
                if (this.bot.status !== 1 /* Universal.Status.ONLINE */)
                    this.bot.online();
                const items = inbox?.items ?? [];
                if (!items.length)
                    await new Promise(resolve => setTimeout(resolve, 250));
                for (const item of items) {
                    this.cursor = Math.max(this.cursor, Number(item.seq) || 0);
                    this.dispatch(item);
                }
                if (typeof inbox?.next === 'number')
                    this.cursor = Math.max(this.cursor, inbox.next);
            }
            catch (error) {
                if (!this.running)
                    return;
                this.failures += 1;
                // 单次抖动不改在线状态；连续失败才把 bot 标为离线，避免端点状态来回跳。
                if (this.failures >= 3)
                    this.bot.offline(error);
                if (this.failures === 1) {
                    this.logger.info('等待抖音私信伴生桥：请确认桥已启动，本机设置页为 %s/setup', this.config.endpoint.replace(/\/+$/, ''));
                }
                this.logger.warn('抖音私信适配器读取失败（连续 %d/%d 次）：%s', this.failures, this.config.failureLimit, error?.message ?? error);
                if (this.failures >= this.config.failureLimit) {
                    this.running = false;
                    this.bot.offline(error);
                    this.logger.error('抖音私信适配器连续失败 %d 次，已停止检测。请确认桥已启动、%s/setup 可打开；修好后重启本插件。', this.failures, this.config.endpoint.replace(/\/+$/, ''));
                    return;
                }
                await new Promise(resolve => setTimeout(resolve, this.config.retryInterval));
            }
        }
    }
    dispatch(item) {
        const peerKey = String(item.peerKey ?? '').trim();
        if (!peerKey)
            return;
        const isGroup = item.conversationType === 'group';
        if (isGroup && !this.config.allowGroups) {
            this.logger.debug('抖音群聊：未开启 allowGroups，跳过 %s', peerKey);
            return;
        }
        if (isGroup && this.config.groupRequireMention && !item.mentioned) {
            this.logger.debug('抖音群聊：未 @ 机器人，跳过 %s', peerKey);
            return;
        }
        if (this.config.allowedPeers.length && !this.config.allowedPeers.includes(peerKey)) {
            this.logger.debug('抖音会话：%s 不在适配器白名单，跳过', peerKey);
            return;
        }
        let content = composeInboundContent(item);
        if (isGroup) {
            const who = String(item.senderName || '群成员');
            content = `[群成员 ${who}] ${content}`;
        }
        if (!content.trim())
            return;
        const timestamp = Date.parse(String(item.occurredAt ?? '')) || Date.now();
        const direct = !isGroup || this.config.groupAsDirect;
        const channelId = direct ? `private:${peerKey}` : `group:${peerKey}`;
        const event = {
            sn: Number(item.seq) || 0,
            type: 'message',
            selfId: this.bot.selfId,
            platform: 'douyin',
            timestamp,
            channel: {
                id: channelId,
                type: direct ? 1 /* Universal.Channel.Type.DIRECT */ : 0 /* Universal.Channel.Type.TEXT */,
            },
            user: direct
                ? { id: peerKey, name: item.peerName || item.senderName || peerKey }
                : { id: String(item.senderId || peerKey), name: item.senderName || peerKey },
            message: {
                id: String(item.id ?? `${peerKey}:${item.seq}`),
                content,
                elements: koishi_1.h.parse(content),
            },
            _type: 'douyin-message',
            _data: item,
        };
        if (this.config.logContent) {
            const preview = content.replace(/\s+/g, ' ').trim().slice(0, this.config.logContentLimit);
            if (isGroup) {
                this.logger.info('来自抖音群 [%s] %s', item.peerName || peerKey, preview || '[非文本内容]');
            }
            else {
                this.logger.info('来自抖音 [%s] %s', item.peerName || item.senderName || peerKey, preview || '[非文本内容]');
            }
        }
        if (isGroup && this.groupAiEnabled) {
            this.logger.debug('抖音群聊：桥已按人格接管，%s 不派发给 HDSI', peerKey);
            return;
        }
        const session = this.bot.session(event);
        session.content = content;
        this.bot.dispatch(session);
        this.logger.debug('抖音：派发入站消息 peer=%s group=%s id=%s', peerKey, isGroup, event.message.id);
    }
}
exports.DouyinAdapter = DouyinAdapter;
function apply(ctx, config) {
    let token = String(config.token ?? '').trim();
    if (!token && config.tokenFile) {
        try {
            token = (0, node_fs_1.readFileSync)((0, node_path_1.resolve)(config.tokenFile), 'utf8').trim();
        }
        catch (error) {
            ctx.logger('adapter-douyin-dm').warn('读取 tokenFile 失败：%s', error?.message ?? error);
        }
    }
    if (!token) {
        ctx.logger('adapter-douyin-dm').warn('未配置抖音伴生桥令牌：请填写 token，或把 tokenFile 指向 bridge-token。');
        return;
    }
    const endpoint = String(config.endpoint ?? '').trim();
    if (!/^(?:http:\/\/)?(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?/.test(endpoint.replace(/^http:\/\//, 'http://'))) {
        ctx.logger('adapter-douyin-dm').warn('伴生桥默认只监听回环地址；当前 endpoint=%s 可能连不上。', endpoint);
    }
    ctx.plugin(DouyinAdapter, { ...config, token });
}
