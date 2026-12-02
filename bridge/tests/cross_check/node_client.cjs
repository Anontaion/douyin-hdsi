const { App } = require('koishi')
const adapter = require('../../../packages/koishi-plugin-adapter-douyin-dm/lib/index.js')

const port = process.env.BRIDGE_PORT
let done = false

async function main() {
  const app = new App({ prefix: '.' })
  app.middleware(async (session, next) => {
    if (session.platform !== 'douyin' || !session.isDirect || done) return next()
    done = true
    await session.send('跨语言测试回复')
    console.log(JSON.stringify({
      platform: session.platform,
      selfId: session.selfId,
      userId: session.userId,
      channelId: session.channelId,
      content: session.content,
      messageId: session.messageId,
      isDirect: session.isDirect,
    }))
    setTimeout(async () => { await app.stop(); process.exit(0) }, 400)
  })
  app.plugin(adapter, {
    endpoint: `http://127.0.0.1:${port}`,
    token: 'cross-token',
    selfId: '',
    pollTimeout: 1,
    allowedPeers: [],
    retryInterval: 500,
    sendTimeout: 10,
  })
  await app.start()
  // 等适配器真正开始长轮询（说明 bootstrap 已拿到游标），再通知外部投递测试消息
  for (let i = 0; i < 60; i++) {
    const res = await fetch(`http://127.0.0.1:${port}/v1/status`, {
      headers: { authorization: `Bearer ${process.env.BRIDGE_TOKEN}` },
    })
    const body = await res.json()
    if (body?.data?.inboxCalls > 0) break
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  console.log('READY')
  setTimeout(() => { console.error('node timeout'); process.exit(2) }, 15000)
}

main().catch((error) => { console.error(error); process.exit(1) })
