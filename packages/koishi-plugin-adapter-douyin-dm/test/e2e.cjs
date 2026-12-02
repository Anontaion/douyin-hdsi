/**
 * 端到端自测：用本地假桥验证适配器
 *  - /v1/status、/v1/inbox 长轮询、/v1/send
 *  - 入站消息能变成 Koishi 私聊会话（platform=douyin / isDirect=true）
 *  - session.send 能把文本写回桥
 *  - 桥返回 unknown 时抛 transportTimeout（HDSI 会记 pending，不盲目重发）
 *
 * 运行：node test/e2e.cjs（需先 npm run build）
 */
const http = require('node:http')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { App } = require('koishi')
const adapter = require('../lib/index.js')

const TOKEN = 'test-token'
const PEER = 'peer-hash-001'
const ACCOUNT = 'douyin-10086'
const sent = []
let inboxCalls = 0
const tokenDir = fs.mkdtempSync(path.join(os.tmpdir(), 'douyin-adapter-'))
const tokenFile = path.join(tokenDir, 'bridge-token')
fs.writeFileSync(tokenFile, TOKEN)

function readBody(req) {
  return new Promise((resolve) => {
    let data = ''
    req.on('data', chunk => data += chunk)
    req.on('end', () => resolve(data ? JSON.parse(data) : {}))
  })
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1')
  const auth = req.headers.authorization
  const json = (code, body) => {
    res.writeHead(code, { 'content-type': 'application/json' })
    res.end(JSON.stringify(body))
  }
  if (auth !== `Bearer ${TOKEN}`) return json(401, { ok: false, error: { code: 'unauthorized', message: 'bad token' } })

  if (url.pathname === '/v1/status') {
    return json(200, { ok: true, data: { state: 'listening', listening: true, bound: true, accountId: ACCOUNT, seq: 0, peer: { key: PEER, name: '测试对象' } } })
  }
  if (url.pathname === '/v1/inbox') {
    inboxCalls += 1
    if (inboxCalls === 1) {
      return json(200, {
        ok: true,
        data: {
          next: 3,
          items: [{
            seq: 1,
            id: 'msg-1',
            peerKey: PEER,
            peerName: '测试对象',
            kind: 'text',
            text: '在吗',
            occurredAt: new Date().toISOString(),
          }, {
            seq: 2,
            id: 'msg-2',
            peerKey: PEER,
            peerName: '测试对象',
            kind: 'text',
            text: '<img src="http://evil.example/x.png">你好',
            occurredAt: new Date().toISOString(),
          }, {
            seq: 3,
            id: 'msg-3',
            peerKey: 'group-hash-001',
            peerName: '测试群',
            senderName: '小明',
            senderId: 'member-1',
            conversationType: 'group',
            kind: 'text',
            text: '群里好',
            occurredAt: new Date().toISOString(),
          }],
        },
      })
    }
    await new Promise(resolve => setTimeout(resolve, 600))
    return json(200, { ok: true, data: { next: 2, items: [] } })
  }
  if (url.pathname === '/v1/send' && req.method === 'POST') {
    const body = await readBody(req)
    sent.push(body)
    if (String(body.text).includes('unknown-case')) {
      return json(200, { ok: true, data: { state: 'unknown', receipt: { state: 'unknown' }, deduped: false } })
    }
    return json(200, { ok: true, data: { state: 'sent', receipt: { id: 'sent-' + sent.length, state: 'sent' }, deduped: false } })
  }
  json(404, { ok: false, error: { code: 'not-found', message: url.pathname } })
})

function waitFor(predicate, timeout = 5000) {
  return new Promise((resolve, reject) => {
    const started = Date.now()
    const timer = setInterval(() => {
      if (predicate()) {
        clearInterval(timer)
        resolve()
      } else if (Date.now() - started > timeout) {
        clearInterval(timer)
        reject(new Error('waitFor timeout'))
      }
    }, 50)
  })
}

async function main() {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const port = server.address().port
  const app = new App({ prefix: '.', autoAssign: false })
  let received
  const sessions = []
  app.middleware(async (session, next) => {
    if (session.platform !== 'douyin' || !session.isDirect) return next()
    sessions.push(session)
    if (received) return next()
    received = session
    await session.send('收到，我在')
  })
  app.plugin(adapter, {
    endpoint: `http://127.0.0.1:${port}`,
    token: '',
    tokenFile,
    selfId: '',
    pollTimeout: 1,
    allowedPeers: [],
    retryInterval: 500,
    sendTimeout: 10,
  })
  await app.start()

  await waitFor(() => received)
  assert.equal(received.platform, 'douyin')
  assert.equal(received.isDirect, true)
  assert.equal(received.selfId, ACCOUNT, 'selfId 应来自桥的 accountId')
  assert.equal(received.userId, PEER)
  assert.equal(received.channelId, `private:${PEER}`)
  assert.equal(received.content, '在吗')
  assert.equal(received.messageId, 'msg-1')

  await waitFor(() => sent.length >= 1)
  assert.equal(sent[0].peerKey, PEER)
  assert.equal(sent[0].text, '收到，我在')

  await waitFor(() => sessions.length >= 3)
  assert.equal(sessions[1].content, '&lt;img src="http://evil.example/x.png"&gt;你好')
  assert.equal(sessions[2].content, '[群成员 小明] 群里好')
  assert.equal(sessions[2].channelId, 'private:group-hash-001')
  assert.equal(sessions[2].userId, 'group-hash-001')
  const injected = require('koishi').h.parse(sessions[1].content)
  assert.equal(injected.some(element => ['img', 'image'].includes(element.type)), false, '用户文本不应生成图片元素')

  const bot = app.bots.find(item => item.platform === 'douyin')
  assert.ok(bot, '适配器应注册 douyin bot')
  await assert.rejects(
    () => bot.sendMessage(`private:${PEER}`, 'unknown-case'),
    (error) => error && error.transportTimeout === true,
    'unknown 结果应抛 transportTimeout',
  )

  console.log('e2e ok: tokenFile + inbound dispatch + outbound send + unknown handling')
  await app.stop()
  server.close()
  fs.rmSync(tokenDir, { recursive: true, force: true })
}

main().then(() => process.exit(0), (error) => {
  console.error(error)
  process.exit(1)
})
