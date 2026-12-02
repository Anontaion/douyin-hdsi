"""Idempotently add the nested-comment reply action to the upstream engine.

The upstream worker is a stdin/stdout RPC with an explicit action whitelist.
Writing a second browser process would fight over the same Playwright profile,
so the only reliable place for this action is inside the existing worker.
This patch is intentionally small and marker-based; it backs up worker.mjs.
"""
from pathlib import Path
import shutil

MODULE = Path(__file__).with_name("comment_reply.mjs")
CREATOR_MODULE = Path(__file__).with_name("creator_latest.mjs")
ACTION_MARKER = "reply_comment:()=>explore('reply_comment',request.args)"
CREATOR_MARKER = "creator_latest:async()=>"
OLD_ACTION = "comment:()=>explore('comment',request.args),"
NEW_ACTION = "comment:()=>explore('comment',request.args),reply_comment:()=>explore('reply_comment',request.args),"
CREATOR_ACTION = ("creator_latest:async()=>{const {creatorLatest}=await import('./creator_latest.mjs');"
                  "return await creatorLatest(request.args,{context,page,settings,snapshot,siteHost,mediaHost,publicURL});},")
LITE_MARKER = "const lite=config.browser_lite!==false;"
LITE_OPTIONS_OLD = "const options={headless:!!config.headless,viewport:{width:1280,height:900},acceptDownloads:true};"
LITE_OPTIONS_NEW = ("const lite=config.browser_lite!==false;\n"
    "  const liteWidth=Math.max(640,Math.min(1600,Number(config.browser_window_width)||960));\n"
    "  const liteHeight=Math.max(480,Math.min(1200,Number(config.browser_window_height)||720));\n"
    "  const options={headless:!!config.headless,viewport:{width:liteWidth,height:liteHeight},acceptDownloads:true};\n"
    "  if(lite)options.args=['--disable-gpu','--disable-gpu-compositing','--disable-dev-shm-usage',"
    "'--disable-extensions','--disable-component-extensions-with-background-pages','--disable-background-networking',"
    "'--disable-sync','--disable-default-apps','--disable-breakpad','--disable-crash-reporter','--mute-audio',"
    "'--no-first-run','--no-default-browser-check','--renderer-process-limit=2','--process-per-site',"
    "'--disable-features=Translate,BackForwardCache,OptimizationHints,MediaRouter',"
    "'--js-flags=--max-old-space-size=512',`--window-size=${liteWidth},${liteHeight}`];")
CLOSE_PAGES_OLD = "page=context.pages()[0] || await context.newPage();"
CLOSE_PAGES_NEW = ("page=context.pages()[0] || await context.newPage();\n"
    "  for(const extra of context.pages()){if(extra!==page)await extra.close().catch(()=>{});}")
TRANSPORT_MARKER = "'browser_lite':bool(self.config.get('browser_lite',True))"
TRANSPORT_OLD = "'headless':bool(self.config.get('browser_headless',False))}"
TRANSPORT_NEW = ("'headless':bool(self.config.get('browser_headless',False)),"
    "'browser_lite':bool(self.config.get('browser_lite',True)),"
    "'browser_window_width':int(self.config.get('browser_window_width',960) or 960),"
    "'browser_window_height':int(self.config.get('browser_window_height',720) or 720)}")
CONFIG_MARKER = "'browser_lite':True"
CONFIG_OLD = "'media_dir':'','browser_profile':'','browser_type':'自动选择','browser_headless':False,"
CONFIG_NEW = ("'media_dir':'','browser_profile':'','browser_type':'自动选择','browser_headless':False,"
    "'browser_lite':True,'browser_window_width':960,'browser_window_height':720,")


def patch_engine(engine: Path) -> str:
    engine = Path(engine).expanduser().resolve()
    browser = engine / "mimi_douyin" / "browser"
    worker = browser / "worker.mjs"
    if not worker.is_file():
        return "engine-patch-skipped: worker.mjs not found"
    text = worker.read_text("utf-8")
    original = text
    targets = [(MODULE, browser / "comment_reply.mjs"), (CREATOR_MODULE, browser / "creator_latest.mjs")]
    modules_changed = False
    for module, target in targets:
        source = module.read_text("utf-8")
        if not target.exists() or target.read_text("utf-8") != source:
            target.write_text(source, encoding="utf-8")
            modules_changed = True

    backup = worker.with_suffix(worker.suffix + ".bak-reply-comment")
    if not backup.exists():
        shutil.copy2(worker, backup)

    # 1) 嵌套评论回复动作。
    if ACTION_MARKER not in text:
        if OLD_ACTION not in text:
            return "engine-patch-skipped: worker action table changed; copy comment_reply.mjs and patch manually"
        text = text.replace(OLD_ACTION, NEW_ACTION, 1)
    if ACTION_MARKER not in text:
        return "engine-patch-skipped: reply_comment action not added"

    # 2) 博主主页最新作品动作。
    if CREATOR_MARKER not in text:
        if NEW_ACTION in text:
            text = text.replace(NEW_ACTION, NEW_ACTION + CREATOR_ACTION, 1)
        elif OLD_ACTION in text:
            text = text.replace(OLD_ACTION, NEW_ACTION + CREATOR_ACTION, 1)
        else:
            return "engine-patch-skipped: creator_latest action not added"
    if CREATOR_MARKER not in text:
        return "engine-patch-skipped: creator_latest action not added"

    # 3) explore() 顶部的 reply_comment 分支。
    branch = ("async function explore(action,args) {\n"
              "  if(action==='reply_comment'){const {replyToComment}=await import('./comment_reply.mjs');"
              "return await replyToComment(args,{context,page,settings,snapshot,siteHost,mediaHost,publicURL});}\n")
    if "replyToComment" not in text:
        old_head = "async function explore(action,args) {\n"
        if old_head not in text:
            return "engine-patch-skipped: explore() head changed; copy comment_reply.mjs and patch manually"
        text = text.replace(old_head, branch, 1)

    # 4) 低内存启动参数 + 小窗口；旧版 worker 只改这一处即可。
    lite_changed = False
    if LITE_MARKER not in text and LITE_OPTIONS_OLD in text:
        text = text.replace(LITE_OPTIONS_OLD, LITE_OPTIONS_NEW, 1)
        lite_changed = True
    if CLOSE_PAGES_NEW not in text and CLOSE_PAGES_OLD in text:
        text = text.replace(CLOSE_PAGES_OLD, CLOSE_PAGES_NEW, 1)
        lite_changed = True
    lite_applied = LITE_MARKER in text

    # 5) 把新配置从 transport.py/config.py 传进 worker；老引擎没有这些键。
    python_changed = False
    transport = engine / "mimi_douyin" / "transport.py"
    config_py = engine / "mimi_douyin" / "config.py"
    if lite_applied and transport.is_file():
        source = transport.read_text("utf-8")
        if TRANSPORT_MARKER not in source and TRANSPORT_OLD in source:
            transport.write_text(source.replace(TRANSPORT_OLD, TRANSPORT_NEW, 1), encoding="utf-8")
            python_changed = True
    if lite_applied and config_py.is_file():
        source = config_py.read_text("utf-8")
        if CONFIG_MARKER not in source and CONFIG_OLD in source:
            config_py.write_text(source.replace(CONFIG_OLD, CONFIG_NEW, 1), encoding="utf-8")
            python_changed = True

    worker.write_text(text, encoding="utf-8")
    if text == original and not modules_changed and not python_changed:
        return "engine-patch-already"
    if not lite_applied:
        return "engine-patch-applied: lite browser options skipped (launch line changed)"
    return "engine-patch-applied"
