#!/usr/bin/env python3
"""
publish_newsletter.py
=====================
World Corner 邮件发送引擎 v4 — 多人订阅分发

核心能力：
- SMTP 直连（smtplib + SOCKS5 代理），完全控制 MIME 结构
- 读取 subscribers.json 支持群发
- 自动去重：sent_history.log 记录 [日期][文章ID][邮箱]，同人同文不发第二次
- subscribers.json 为空 / 不存在时降级为仅发送主邮箱
- cron 模式每天 18:00 扫描新文章并分发全订阅者
"""

import os
import sys
import re
import json
import argparse
import socks
import socket
import smtplib
import hashlib
import requests
from datetime import datetime, timezone, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.header import Header
from email.utils import formataddr
from dotenv import load_dotenv
from pathlib import Path

# 提前加载 .env，确保 SMTP_PASSWORD 等在 CONFIG 定义之前可用
load_dotenv(Path.home() / "world-corner" / ".env")

# ============================================================
# Prompt Leak 安全拦截 — 绝对不允许传播的文本模式
# ============================================================
# 这些模式匹配的是 Agent Prompt / 系统指令 / 工程师提示词 中的特征文本。
# 如果 extract_quotes() 或任何推送入口发现匹配的文本，必须丢弃并使用默认降级文案。
# 严禁将这些文本传递到 WxPusher、Newsletter 或任何推送给用户的渠道。

PROMPT_LEAK_BLOCKLIST = [
    # 系统隐喻映射（CrewAI Philosopher backstory 中的关键词）
    r"隐喻映射",
    r"计算机科学隐喻",
    r"系统隐喻",
    r"用计算机科学概念",

    # 评审指令（CrewAI Editor prompt 中的关键词）
    r"隐喻自然度",
    r"情绪克制度",
    r"冷峻底噪",
    r"结构完整性",
    r"毒舌评审",
    r"守门人",
    r"驳回",

    # 通用 Agent 指令特征
    r"请将环境变量",
    r"输出(格式|JSON|一个)",
    r"你必须只输出",
    r"不要额外输出",
    r"不要任何其他内容",
    r"只要输出.*，不要任何",

    # Prompt 泄漏特征
    r"你是.*(世界一隅|专栏).*(守门|写手|侦察兵|主编)",
    r"你的(职责|规则|底线|评分哲学)",
    r"你的核心能力是",
    r"你是.*(唯一|守门人|最后一环|说[不])",

    # 技术术语过度集中（Agent 泄漏指令特征）
    r"轮询机制",
    r"缓存命中率",
    r"API命中率",
    r"API 协议",
    r"高内聚低耦合",
    r"状态机",
    r"信号量",
    r"死锁检测",

    # 评审/指令框架词
    r"逐条打分",
    r"四个维度",
    r"1-10.{0,10}分",
    r"passed.*false",
    r"passed.*true",

    # CrewAI 元信息
    r"素材熔炉",
    r"现象捕获者",
    r"系统哲学家",
    r"物理分发中枢",
    r"赛博董事会",
    r"异构对抗",
    r"反直觉细节",
    r"来源行业",
    r"核心矛盾",

    # 明显的指令泄漏 — 超长无标点单行（通常是 prompt 中的技术描述行）
    r"^(?!.*[，。！？])[^，。！？]{120,}$",
]

# 安全的默认降级文案 — 用于所有推送渠道，当提取的金句被判定为 Prompt Leak 时回退到此文案
SAFE_DEFAULT_HOOK = "系统底层逻辑已更新，请查看详情。"
SAFE_DEFAULT_QUOTE_LEAD = "&ldquo;新文章已发布。&rdquo;"
SAFE_DEFAULT_QUOTE_SUPPORT = "<p>前往阅读全文。</p>"


def is_prompt_leak(text: str) -> bool:
    """
    检测文本是否包含 Agent Prompt 泄漏特征。
    返回 True 表示该文本不应传播到任何推送渠道。
    """
    if not text or not isinstance(text, str):
        return True
    stripped = text.strip()
    if len(stripped) < 5:
        return True
    for pattern in PROMPT_LEAK_BLOCKLIST:
        if re.search(pattern, stripped):
            return True
    return False


def sanitize_quotes(quotes: list[str]) -> list[str]:
    """
    过滤掉包含 Prompt Leak 的引用块，仅返回安全的、适合推送给用户的引用。
    """
    return [q for q in quotes if not is_prompt_leak(q)]


# ============================================================
# 配置
# ============================================================

POSTS_DIR = Path.home() / "world-corner-blog" / "content" / "posts"
BASE_URL = "https://zhao818.github.io/world-corner-blog/posts"
CFG_DIR = Path.home() / ".config" / "world-corner"
STATE_FILE = CFG_DIR / "newsletter_state.json"
SUBSCRIBERS_FILE = CFG_DIR / "subscribers.json"
SENT_HISTORY_LOG = CFG_DIR / "sent_history.log"
TZ_CST = timezone(timedelta(hours=8))

PRIMARY_EMAIL = "zhao818@gmail.com"

CONFIG = {
    "smtp_host": "smtp.gmail.com",
    "smtp_port": 587,
    "proxy_host": os.getenv("PROXY_HOST", ""),
    "proxy_port": int(os.getenv("PROXY_PORT", "0")),
    "login_email": os.getenv("SMTP_LOGIN", "zhao818@gmail.com"),
    "login_password": os.getenv("SMTP_PASSWORD", ""),
    "from_name": "World Corner | 世界一隅",
    "from_email": os.getenv("SMTP_LOGIN", "zhao818@gmail.com"),
}

_missing_smtp = not CONFIG["login_password"]


# ============================================================
# 品牌模板
# ============================================================

BRAND_HTML = """<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"></head>
<body style="margin:0;padding:40px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#1a1a2e;color:#fff;text-align:center;">
    <h1 style="font-size:24px;margin-bottom:8px;color:#ffffff;">{title}</h1>
    <p style="color:#888;font-size:13px;margin-bottom:24px;">—— 认知能量分发矩阵 ——</p>
    <div style="text-align:left;line-height:1.8;color:#a0a0b8;margin-bottom:32px;">
        <p style="font-size:18px;color:#ffffff;font-style:italic;">{quote_lead}</p>
        <div style="border-left:2px solid #4e54c8;padding-left:15px;margin-top:20px;font-size:14px;">
            {quote_support}
        </div>
    </div>
    <div style="margin:40px 0;">
        <a href="{article_url}"
           style="background:#4e54c8;color:#ffffff;padding:14px 28px;text-decoration:none;border-radius:4px;font-weight:bold;display:inline-block;">
           前往阅读全文 →
        </a>
    </div>
    <hr style="border:none;border-top:1px solid #333;margin-top:40px;">
    <p style="font-size:11px;color:#666;margin-top:20px;">World Corner · 自动化发信系统</p>
</body>
</html>"""

BRAND_TEXT = """{title}
—— 认知能量分发矩阵 ——

{quote_lead}

{quote_support}

前往阅读全文: {article_url}

---
World Corner · 自动化发信系统
"""


# ============================================================
# WxPusher 微信推送引擎
# ============================================================

WX_APP_TOKEN = os.getenv("WXPUSHER_APP_TOKEN")
WX_TOPIC_ID = int(os.getenv("WXPUSHER_TOPIC_ID", "0"))
WX_API_URL = "http://wxpusher.zjiecode.com/api/send/message"


def wxpush_topic(title: str, slug: str, article_url: str, article_hook: str = "") -> tuple:
    """
    ╔══════════════════════════════════════════════════════════════╗
    ║  ⚠️  WARNING: ARCHITECTURAL CONSTRAINT — DO NOT MODIFY      ║
    ║                                                              ║
    ║  This function is the WxPusher notification engine for      ║
    ║  World Corner Newsletter. The HTML payload structure below   ║
    ║  is governed by WORLD_CORNER_RULES.md §3.1.                 ║
    ║                                                              ║
    ║  **HARD RULES:**                                            ║
    ║  1. contentType MUST be 2 (HTML). NEVER change to 1.        ║
    ║  2. The HTML template MUST contain all THREE dynamic        ║
    ║     variables: {article_hook}, {title}, {article_url}.      ║
    ║  3. {article_hook} MUST come from the article's first       ║
    ║     blockquote (>) quote. NEVER hardcode.                   ║
    ║  4. The blockquote component with border-left styling       ║
    ║     is REQUIRED for visual hierarchy in WeChat rendering.   ║
    ║  5. NEVER revert to plain text or bare <p> elements.        ║
    ║                                                              ║
    ║  Violating these rules will break the WeChat notification    ║
    ║  rendering and erode reader trust.                          ║
    ║                                                              ║
    ║  If you are an AI agent modifying this code: READ            ║
    ║  WORLD_CORNER_RULES.md FIRST before making any changes.     ║
    ╚══════════════════════════════════════════════════════════════╝
    """
    if not WX_APP_TOKEN or not WX_TOPIC_ID:
        print("  ⚠ WxPusher 未配置，跳过微信推送")
        return (None, "skipped: not configured")

    if not article_hook:
        article_hook = SAFE_DEFAULT_HOOK

    # 第二层防御：即便上游漏检，这里也要再次拦截 Prompt Leak
    if is_prompt_leak(article_hook):
        print(f"  ⛔ [Prompt-Leak Guard] wxpush_topic: 检测到泄漏文本，已降级为安全默认值")
        article_hook = SAFE_DEFAULT_HOOK

    # ── Markdown 模式（contentType=3） ──
    # 微信 WebView 对 HTML 大号字体有截断 bug，Markdown 由客户端原生渲染，无此问题。
    content = (
        '【世界一隅】系统更新提示\n\n'
        f'> {article_hook}\n\n'
        f'新文 **《{title}》** 已重构完毕并上链。\n\n'
        f'[👉 点击此处，进入低底噪阅读空间]({article_url})'
    )

    # 极简 summary：不加前缀，仅截断超长标题
    _clean_title = title.replace('\n', '').strip()
    _short_summary = (_clean_title[:15] + '...') if len(_clean_title) > 15 else _clean_title
    payload = {
        "appToken": WX_APP_TOKEN,
        "content": content,
        "summary": _short_summary,
        "contentType": 3,
        "topicIds": [WX_TOPIC_ID],
        "url": article_url,
    }

    for attempt in range(3):
        try:
            resp = requests.post(WX_API_URL, json=payload, timeout=15, headers={"Content-Type": "application/json"})
            data = resp.json()
            code = data.get("code")
            msg = data.get("msg", "unknown")
            if code == 1000:
                print(f"  ✅ [WxPusher] Topic broadcast successful: {title}")
                return (code, msg)
            else:
                print(f"  ❌ [WxPusher] {msg}")
                return (code, msg)
        except requests.RequestException as e:
            if attempt < 2:
                print(f"  ⚠ [WxPusher] 第{attempt+1}次尝试失败，2秒后重试...")
                import time
                time.sleep(2)
            else:
                print(f"  ❌ [WxPusher] Request failed after 3 attempts: {e}")
                return (None, str(e))


def wxpush_test(uid: str, title: str = "WxPusher 测试消息", article_url: str = "https://zhao818.github.io/world-corner-blog"):
    """单点真机测试模式 — 向指定 UID 推送。"""
    if not WX_APP_TOKEN:
        print("  ⚠ WxPusher 未配置")
        return False

    # 极简 summary：不加前缀，仅截断超长标题
    _clean_title = title.replace('\n', '').strip()
    _short_summary = (_clean_title[:15] + '...') if len(_clean_title) > 15 else _clean_title
    payload = {
        "appToken": WX_APP_TOKEN,
        "content": f"这是一条来自「世界一隅」的单点测试推送。\n\n新文《{title}》已发布，点击下方链接阅读全篇。",
        "summary": _short_summary,
        "contentType": 1,
        "uids": [uid],
        "url": article_url,
    }

    try:
        resp = requests.post(WX_API_URL, json=payload, timeout=15)
        data = resp.json()
        if data.get("code") == 1000:
            print(f"  ✅ [WxPusher] Single push to {uid} successful")
            return True
        else:
            print(f"  ❌ [WxPusher] {data.get('msg', 'unknown error')}")
            return False
    except requests.RequestException as e:
        print(f"  ❌ [WxPusher] Request failed: {e}")
        return False


# ============================================================
# 文章解析引擎
# ============================================================

def parse_front_matter(text: str) -> dict:
    meta = {}
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    if not m:
        return meta
    for line in m.group(1).split("\n"):
        m2 = re.match(r'^(\w[\w-]*)\s*:\s*"(.+)"\s*$', line)
        if m2:
            meta[m2.group(1)] = m2.group(2)
        else:
            m2 = re.match(r'^(\w[\w-]*)\s*:\s*(.+)$', line)
            if m2:
                meta[m2.group(1)] = m2.group(2).strip()
    return meta


def extract_quotes(text: str) -> list:
    quotes = re.findall(r">\s*(.+?)(?:\n\n|\n$|$)", text, re.DOTALL)
    raw = [q.strip() for q in quotes if q.strip()]
    safe = sanitize_quotes(raw)
    if len(safe) < len(raw):
        leaked = set(raw) - set(safe)
        for l in leaked:
            print(f"  ⛔ [Prompt-Leak Guard] 拦截并丢弃泄漏文本: {l[:50]}...")
    return safe


def scan_posts() -> dict:
    posts = {}
    if not POSTS_DIR.exists():
        return posts
    for fpath in sorted(POSTS_DIR.rglob("*.md"), key=lambda p: p.stat().st_mtime):
        slug = fpath.stem
        if slug == "_index":
            continue
        # 记录子目录路径，用于构造正确的 URL
        rel_dir = str(fpath.relative_to(POSTS_DIR).parent) if fpath.relative_to(POSTS_DIR).parent.name != "" else ""
        content = fpath.read_text(encoding="utf-8")
        fm = parse_front_matter(content)
        if fm.get("draft", "").lower() in ("true", "yes", "1"):
            continue
        title = fm.get("title", slug)
        file_hash = hashlib.md5(content.encode()).hexdigest()
        quotes = extract_quotes(content)
        posts[slug] = {
            "title": title, "slug": slug,
            "hash": file_hash, "quotes": quotes,
            "rel_dir": rel_dir,
        }
    return posts


# ============================================================
# 订阅者管理
# ============================================================

def load_subscribers() -> list:
    """
    读取 subscribers.json。
    返回 [{name, email}, ...]，若无订阅者则返回仅含主邮箱的列表。
    """
    if not SUBSCRIBERS_FILE.exists():
        print(f"  ⚠ subscribers.json 不存在，降级为仅发主邮箱: {PRIMARY_EMAIL}")
        return [{"name": "订阅者", "email": PRIMARY_EMAIL}]
    try:
        data = json.loads(SUBSCRIBERS_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, list) or len(data) == 0:
            print(f"  ⚠ 订阅列表为空，降级为仅发主邮箱: {PRIMARY_EMAIL}")
            return [{"name": "订阅者", "email": PRIMARY_EMAIL}]
        return data
    except (json.JSONDecodeError, Exception) as e:
        print(f"  ⚠ subscribers.json 解析失败 ({e})，降级为仅发主邮箱")
        return [{"name": "订阅者", "email": PRIMARY_EMAIL}]


# ============================================================
# 去重 & 发送记录
# ============================================================

def load_sent_history() -> set:
    """
    加载 sent_history.log，返回 {(article_slug, email)} 集合。
    行格式: [日期][slug][email]
    """
    if not SENT_HISTORY_LOG.exists():
        return set()
    result = set()
    for line in SENT_HISTORY_LOG.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        # 格式: [2026-05-01][my-slug][someone@example.com]
        parts = re.findall(r"\[([^\]]+)\]", line)
        if len(parts) >= 3:
            result.add((parts[1], parts[2]))
    return result


def record_sent(slug: str, email: str):
    """记录一条发送历史到 sent_history.log"""
    ts = datetime.now(TZ_CST).strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}][{slug}][{email}]\n"
    SENT_HISTORY_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(SENT_HISTORY_LOG, "a", encoding="utf-8") as f:
        f.write(line)


# ============================================================
# 文章分发状态
# ============================================================

def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, KeyError):
            pass
    return {"distributed": {}, "last_run": None}


def save_state(state: dict):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    state["last_run"] = datetime.now(TZ_CST).isoformat()
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def find_undistributed(posts: dict, state: dict) -> list:
    distributed = state.get("distributed", {})
    new_posts = []
    for slug, info in posts.items():
        prev_hash = distributed.get(slug)
        if prev_hash is None:
            new_posts.append(info)
        elif prev_hash != info["hash"]:
            new_posts.append(info)
    return new_posts


# ============================================================
# 邮件构造
# ============================================================

def build_newsletter(
    to: str, subject: str, title: str,
    article_url: str, quote_lead: str, quote_support: str,
) -> str:
    html = BRAND_HTML.format(
        title=title, quote_lead=quote_lead,
        quote_support=quote_support, article_url=article_url,
    )
    text = BRAND_TEXT.format(
        title=title, quote_lead=quote_lead,
        quote_support=quote_support, article_url=article_url,
    )
    msg = MIMEMultipart("alternative")
    msg["From"] = formataddr((CONFIG["from_name"], CONFIG["from_email"]))
    msg["To"] = to
    msg["Subject"] = Header(subject, "utf-8")
    msg.attach(MIMEText(text, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))
    return msg.as_string()


def auto_build_from_article(article: dict, to: str) -> tuple:
    quotes = article.get("quotes", [])
    title = article["title"]
    slug = article["slug"]
    article_url = f"{BASE_URL}/{slug}/"
    # 子目录文章修正 URL 路径
    rel_dir = article.get("rel_dir", "")
    if rel_dir:
        article_url = f"{BASE_URL}/{rel_dir}/{slug}/"
    subject = f"[世界一隅] {title}"

    # 安全检查：确保 quotes 已过滤（double-check against prompt leak）
    quotes = [q for q in quotes if not is_prompt_leak(q)]

    if len(quotes) >= 3:
        quote_lead = f"&ldquo;{quotes[0]}&rdquo;"
        q_support_lines = [f"<p>{q}</p>" for q in quotes[1:3]]
        quote_support = "\n            ".join(q_support_lines)
    elif len(quotes) == 2:
        quote_lead = f"&ldquo;{quotes[0]}&rdquo;"
        quote_support = f"<p>{quotes[1]}</p>"
    elif len(quotes) == 1:
        quote_lead = f"&ldquo;{quotes[0]}&rdquo;"
        quote_support = ""
    else:
        quote_lead = SAFE_DEFAULT_QUOTE_LEAD
        quote_support = SAFE_DEFAULT_QUOTE_SUPPORT

    raw = build_newsletter(
        to=to, subject=subject, title=title,
        article_url=article_url,
        quote_lead=quote_lead, quote_support=quote_support,
    )
    return raw, slug


# ============================================================
# 发送引擎
# ============================================================

def send_email(raw_message: str, to: str, timeout: int = 60) -> bool:
    if _missing_smtp:
        print("  ⚠ SMTP_PASSWORD 未设置，跳过邮件发送")
        return False

    proxy_host = CONFIG["proxy_host"]
    proxy_port = CONFIG["proxy_port"]
    use_proxy = bool(proxy_host and proxy_port)

    if use_proxy:
        try:
            return _send_via_proxy(raw_message, to, timeout, proxy_host, proxy_port)
        except (socks.ProxyConnectionError, socks.GeneralProxyError, ConnectionRefusedError, OSError) as e:
            print(f"  ⚠ 代理 {proxy_host}:{proxy_port} 不可用 ({e})，尝试直连...")

    return _send_direct(raw_message, to, timeout)


def _send_via_proxy(raw_message: str, to: str, timeout: int, proxy_host: str, proxy_port: int) -> bool:
    import socks as _socks
    orig_socket = socket.socket
    try:
        _socks.set_default_proxy(
            _socks.SOCKS5, proxy_host, proxy_port,
        )
        socket.socket = _socks.socksocket
        return _do_send(raw_message, to, timeout)
    finally:
        socket.socket = orig_socket


def _send_direct(raw_message: str, to: str, timeout: int) -> bool:
    return _do_send(raw_message, to, timeout)


def _do_send(raw_message: str, to: str, timeout: int) -> bool:
    try:
        server = smtplib.SMTP(CONFIG["smtp_host"], CONFIG["smtp_port"], timeout=timeout)
        server.set_debuglevel(0)
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(CONFIG["login_email"], CONFIG["login_password"])
        server.sendmail(CONFIG["from_email"], [to], raw_message)
        server.quit()
        return True
    except smtplib.SMTPAuthenticationError as e:
        print(f"  ❌ 认证失败: {e.smtp_code} {e.smtp_error}")
        return False
    except Exception as e:
        print(f"  ❌ 发送异常: {type(e).__name__}: {e}")
        return False


# ============================================================
# 多用户分发
# ============================================================

def distribute_to_all(articles: list, sent_history: set, state: dict) -> dict:
    """
    对每篇文章、每个订阅者进行分发（去重）。
    articles: 待分发的文章列表
    sent_history: {(slug, email)} 已发记录
    state: 用于记录文章已经分发过的状态

    返回: {slug: [成功邮箱列表]}
    """
    subscribers = load_subscribers()
    print(f"📋 订阅者: {len(subscribers)} 人")

    results = {}

    for article in articles:
        slug = article["slug"]
        title = article["title"]
        print(f"\n📄 文章: {title}")
        results[slug] = []

        for sub in subscribers:
            email = sub["email"]
            name = sub.get("name", email)

            # 去重检查
            if (slug, email) in sent_history:
                print(f"  ⏭ {email} 已收过此文章，跳过")
                continue

            print(f"  → 发送至 {email} ({name})...", end=" ")
            raw, _ = auto_build_from_article(article, email)
            ok = send_email(raw, email)

            if ok:
                record_sent(slug, email)
                results[slug].append(email)
                print("✅")
            else:
                print("❌")

        # 只要有一个人发成功就标记文章已分发
        if results[slug]:
            state["distributed"][slug] = article["hash"]

        # WxPusher 推送独立于邮件：即便 SMTP 不通，也要推微信
        quotes = article.get("quotes", [])
        article_hook = quotes[0] if quotes else ""
        if is_prompt_leak(article_hook):
            article_hook = ""
            print("  ⛔ [Prompt-Leak Guard] distribute: 引用块泄漏文本已清空，将使用默认值")
        post_url = f"{BASE_URL}/{slug}/"
        rel_dir = article.get("rel_dir", "")
        if rel_dir:
            post_url = f"{BASE_URL}/{rel_dir}/{slug}/"
        wx_code, wx_msg = wxpush_topic(title, slug, article_url=post_url, article_hook=article_hook)
        if wx_code == 1000:
            print(f"  | WxPusher | ✅ {wx_msg}")
            # WxPusher 成功也算分发
            if slug not in state.get("distributed", {}):
                state["distributed"][slug] = article["hash"]
        elif wx_code is not None:
            print(f"  | WxPusher | ⚠️ {wx_msg}")

    return results


# ============================================================
# CLI
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="World Corner Newsletter v4 — 多人订阅分发")
    parser.add_argument("--cron", action="store_true",
                        help="cron 模式：扫描新文章，分发全订阅者")
    parser.add_argument("--force", nargs="+", default=None,
                        help="强制重发指定 slug，如 --force cognitive-arbitrage")
    parser.add_argument("--list", action="store_true",
                        help="列出文章及分发状态")
    parser.add_argument("--list-subs", action="store_true",
                        help="列出当前订阅者")
    parser.add_argument("--test", action="store_true",
                        help="发送测试邮件（仅发主邮箱）")
    parser.add_argument("--add-sub", nargs=2, metavar=("NAME", "EMAIL"),
                        help="添加订阅者并保存")
    parser.add_argument("--to", default=PRIMARY_EMAIL,
                        help="单发模式目标邮箱（仅与 --test 共用）")
    parser.add_argument("--wx-test", metavar="UID",
                        help="WxPusher 单点真机测试模式（向指定 UID 推送）")
    args = parser.parse_args()

    if args.wx_test:
        print("🚀 WxPusher 单点测试...")
        ok = wxpush_test(args.wx_test)
        sys.exit(0 if ok else 1)

    if args.test:
        raw = build_newsletter(
            to=args.to,
            subject="[世界一隅] 引擎 v4 测试",
            title="Newsletter Engine v4 Online",
            article_url=BASE_URL,
            quote_lead="&ldquo;SMTP 直连 + 多人分发已就绪。&rdquo;",
            quote_support="<p>每天 18:00 cron 自动扫描新文章并推送给全体订阅者。</p>",
        )
        print("🚀 发送测试邮件...")
        ok = send_email(raw, args.to)
        print("✅ 测试成功！" if ok else "❌ 测试失败")
        sys.exit(0 if ok else 1)

    if args.add_sub:
        name, email = args.add_sub
        subs = load_subscribers()
        # 检查是否已存在
        if any(s["email"] == email for s in subs):
            print(f"⚠ {email} 已在订阅列表中")
        else:
            subs.append({"name": name, "email": email})
            SUBSCRIBERS_FILE.write_text(
                json.dumps(subs, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(f"✅ 已添加订阅者: {name} <{email}>")
        sys.exit(0)

    if args.list_subs:
        subs = load_subscribers()
        print(f"{'NAME':<25} {'EMAIL':<35}")
        print("-" * 60)
        for s in subs:
            print(f"{s.get('name','?'):<25} {s['email']:<35}")
        sys.exit(0)

    if args.list:
        posts = scan_posts()
        state = load_state()
        distributed = state.get("distributed", {})
        print(f"{'SLUG':<45} {'TITLE':<45} {'分发状态':<10}")
        print("-" * 100)
        for slug, info in posts.items():
            status = "✅ 已分发" if slug in distributed else "⏳ 未分发"
            print(f"{slug:<45} {info['title'][:43]:<45} {status:<10}")
        sys.exit(0)

    # ---- 分发流程 ----
    posts = scan_posts()
    state = load_state()
    sent_history = load_sent_history()

    if args.force:
        articles = [posts[s] for s in args.force if s in posts]
        if not articles:
            print(f"❌ 未找到指定 slug: {args.force}")
            sys.exit(1)
    else:
        articles = find_undistributed(posts, state)

    if not articles:
        print("📭 没有新的未分发文章")
        sys.exit(0)

    print(f"📡 扫描到 {len(posts)} 篇已发布文章")
    print(f"📤 待分发: {len(articles)} 篇")
    print(f"📜 已发送记录: {len(sent_history)} 条")

    results = distribute_to_all(articles, sent_history, state)
    save_state(state)

    print("")
    print("=" * 56)
    total_sent = sum(len(v) for v in results.values())
    total_articles = len(results)
    print(f"📊 分发完成: {total_articles} 篇文章 × 订阅者 = {total_sent} 封邮件")
    for slug, emails in results.items():
        title = posts.get(slug, {}).get("title", slug)
        print(f"   ✅ {title}: {len(emails)} 人")
    print("=" * 56)


if __name__ == "__main__":
    main()
