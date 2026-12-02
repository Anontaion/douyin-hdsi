/**
 * 抖音“点某条评论后的嵌套回复”浏览器动作。
 *
 * 上游 engine 只提供作品下顶层评论（explore.mjs:publishComment）。这个模块
 * 通过同一个 Playwright 页面找到目标评论、点“回复”，再复用评论输入框提交。
 * 抖音评论 DOM 会变，所以选择器按 data-e2e / class 关键词做了多级回退；
 * 找不到目标时宁可报错，也不把回复发到错误的评论下。
 */
import {openBackgroundPage} from './browser_actions.mjs';
import {getCommentEditor,getCommentSubmit,captureEmptyCommentControls} from './comment_ui.mjs';

function validate(args, siteHost) {
  const source = new URL(args.url);
  const postID = source.pathname.match(/^\/(?:video|note)\/(\d{12,24})\/?$/)?.[1];
  const target = String(args.target || '').trim();
  const text = String(args.text || '').trim();
  if (source.protocol !== 'https:' || !siteHost(source.hostname) || source.username || source.password || !postID)
    throw new Error('嵌套回复需要有效的 https 抖音作品链接。');
  if (!target) throw new Error('嵌套回复需要目标评论正文，用来定位回复对象。');
  if (!text || text.length > 200) throw new Error('嵌套回复正文应为 1～200 字。');
  return {source, postID, target, text};
}

export async function replyToComment(args, environment) {
  const {context, page, siteHost} = environment;
  const {source, postID, target, text} = validate(args, siteHost);
  const tab = await openBackgroundPage(context, page);
  try {
    await tab.goto(source.href, {waitUntil: 'domcontentloaded', timeout: 45000});
    if (/验证码|安全验证/.test(await tab.title())) throw new Error('评论页要求账号验证，请先手动完成。');
    const current = new URL(tab.url());
    if (current.protocol !== 'https:' || !siteHost(current.hostname) || current.username || current.password
      || current.pathname.match(/^\/(?:video|note)\/(\d{12,24})\/?$/)?.[1] !== postID)
      throw new Error('作品页目标已改变，未提交回复。');

    await tab.waitForSelector('[data-e2e="comment-list"],[class*="comment-list"],[class*="commentList"]', {timeout: 15000}).catch(() => {});
    let item = tab.locator('[data-e2e="comment-item"],[class*="comment-item"],[class*="commentItem"],[class*="CommentItem"]')
      .filter({hasText: target}).first();
    if (!await item.count()) {
      // 回退：找包含目标正文、且同层有“回复”按钮的最深元素。
      item = tab.locator('div,li').filter({hasText: target})
        .filter({has: tab.locator('button,span,div').filter({hasText: /^回复$/})}).last();
    }
    if (!await item.count()) throw new Error('没有在评论区找到目标评论，可能被折叠或需要先展开回复。');

    const reply = item.getByText('回复', {exact: true}).first();
    if (!await reply.count()) throw new Error('目标评论没有可点击的“回复”入口。');
    await reply.click();
    await tab.waitForTimeout(400);

    const editor = await getCommentEditor(tab);
    await editor.focus();
    await editor.press('Control+A');
    await editor.press('Backspace');
    await captureEmptyCommentControls(tab);
    await tab.keyboard.insertText(text);
    await tab.waitForTimeout(150);
    const entered = await editor.evaluate(node => node.value ?? node.innerText);
    if (String(entered).replace(/[\u200b\ufeff]/g, '').trim() !== text)
      throw new Error('嵌套回复输入不一致，未提交。');

    const submit = await getCommentSubmit(tab);
    const receipt = tab.waitForResponse(response => {
      try {
        const endpoint = new URL(response.url());
        if (!siteHost(endpoint.hostname) || !endpoint.pathname.endsWith('/aweme/v1/web/comment/publish/')
          || response.request().method() !== 'POST') return false;
        const params = new URLSearchParams(response.request().postData() || '');
        return params.get('aweme_id') === postID && params.get('text') === text;
      } catch { return false; }
    }, {timeout: 15000}).then(async response => {
      try { return await response.json(); } catch { return null; }
    }).catch(() => null);

    try {
      await submit.evaluate(button => {
        if (button.disabled || button.getAttribute('aria-disabled') === 'true') throw new Error('回复发送按钮不可用。');
        button.click();
      });
    } catch {
      const result = await receipt;
      if (result?.status_code === 0 && result.comment?.cid)
        return {state: 'sent', post_id: postID, comment_id: String(result.comment.cid), target, receipt: 'server_comment_id'};
      return {state: 'unknown', post_id: postID, target, receipt: 'dispatch_unconfirmed'};
    }
    const result = await receipt;
    if (result?.status_code === 0 && result.comment?.cid)
      return {state: 'sent', post_id: postID, comment_id: String(result.comment.cid), target, receipt: 'server_comment_id'};
    if (result && Number.isFinite(Number(result.status_code)) && Number(result.status_code) !== 0)
      return {state: 'failed', post_id: postID, target, receipt: 'server_rejection'};
    return {state: 'unknown', post_id: postID, target, receipt: 'no_confirmed_comment_id'};
  } finally {
    await tab.close().catch(() => {});
  }
}
