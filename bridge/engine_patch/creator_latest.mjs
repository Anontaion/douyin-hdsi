import {openBackgroundPage} from './browser_actions.mjs';

export async function creatorLatest(args, environment) {
  const {context, page, siteHost} = environment;
  const raw = String(args.url || '').trim();
  let source;
  try {
    source = new URL(raw);
  } catch {
    throw new Error('博主主页链接无效。');
  }
  if (source.protocol !== 'https:' || !siteHost(source.hostname) || source.username || source.password
      || !source.pathname.startsWith('/user/')) {
    throw new Error('请填写抖音博主主页链接（https://www.douyin.com/user/...）。');
  }
  const tab = await openBackgroundPage(context, page);
  try {
    await tab.goto(source.href, {waitUntil: 'domcontentloaded', timeout: 45000});
    if (/验证码|安全验证/.test(await tab.title())) throw new Error('博主主页要求账号验证，请先手动完成。');
    const posts = [];
    const seen = new Set();
    for (let attempt = 0; attempt < 8; attempt++) {
      await tab.waitForTimeout(700);
      const links = await tab.locator('a[href*="/video/"],a[href*="/note/"]')
        .evaluateAll(nodes => nodes.map(node => node.href).filter(Boolean));
      for (const link of links) {
        const match = String(link).match(/\/(video|note)\/(\d{12,24})/);
        if (!match || seen.has(match[2])) continue;
        seen.add(match[2]);
        posts.push({url: `https://www.douyin.com/${match[1]}/${match[2]}`, post_id: match[2], kind: match[1]});
        if (posts.length >= 8) break;
      }
      if (posts.length) break;
      await tab.keyboard.press('End').catch(() => {});
    }
    if (!posts.length) throw new Error('博主主页没有读取到作品链接，可能页面改版或需要登录。');
    return {url: posts[0].url, post_id: posts[0].post_id, kind: posts[0].kind, posts};
  } finally {
    await tab.close().catch(() => {});
  }
}
