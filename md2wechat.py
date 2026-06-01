#!/usr/bin/env python3
"""
md2wechat.py — Markdown → Telegram 推送工具（修复版）
用法: python3 md2wechat.py article.md [--telegram]
配置: ~/.env_wx
"""

import re, json, sys, os, socket, urllib.request, urllib.error, html

# 配置
ENV_FILE = os.path.expanduser("~/.env_wx")
TG_MAX_BYTES = 4096
TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"

# ── Prompt Leak 拦截（与 publish_newsletter.py 同步） ──
PROMPT_LEAK_PATTERNS = [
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

    # 明显的指令泄漏 — 超长无标点单行
    r"^(?!.*[，。！？])[^，。！？]{120,}$",
]

SAFE_DEFAULT_QUOTE = "系统底层逻辑已更新，请查看详情。"


def build_fallback_quotes(body):
    """当原生引用块不够像样时，从正文核心段落自建3条金句"""
    # 去掉代码块、frontmatter残留
    clean = re.sub(r'```.*?```', '', body, flags=re.DOTALL)

    # 候选金句源：加粗句、段首断言、独立短句
    candidates = []

    # 1. 提取 **加粗** 的重点句
    bold = re.findall(r'\*\*(.+?)\*\*', clean)
    candidates.extend(b.strip() for b in bold if 8 < len(b) < 100)

    # 2. 提取章节标题（去掉编号前缀）
    headers = re.findall(r'^#{1,3}\s+(?:[一二三四五六七八九十、]+)?(.+)$', clean, re.MULTILINE)
    candidates.extend(h.strip() for h in headers if 5 < len(h) < 60)

    # 3. 提取以判断句/定义句结尾的短段落（句号/问号结尾，不含标点列表）
    paras = re.split(r'\n\s*\n', clean)
    for p in paras:
        p = p.strip()
        if not p:
            continue
        lines = [l.strip() for l in p.split('\n') if l.strip() and not l.strip().startswith(('#', '>', '-', '*', '`'))]
        for line in lines:
            # 断言式短句：20-100字，句号/问号/感叹号结尾，不含冒号列表
            if 15 < len(line) < 120 and line[-1] in '。？！':
                # 去掉引号包裹
                line = line.strip('"\'""「」')
                candidates.append(line)

    # 去重（保留顺序）
    seen = set()
    unique = []
    for c in candidates:
        key = c[:20]
        if key not in seen:
            seen.add(key)
            unique.append(c)

    # 选前3条，最少15字
    result = [q for q in unique if len(q) >= 15][:3]
    if len(result) < 3 and candidates:
        result = [q for q in unique if len(q) >= 10][:3]
    return result if len(result) >= 2 else []

def is_prompt_leak(text):
    """检测文本是否包含 Agent Prompt 泄漏特征"""
    if not text or not isinstance(text, str):
        return True
    stripped = text.strip()
    if len(stripped) < 5:
        return True
    for pat in PROMPT_LEAK_PATTERNS:
        if re.search(pat, stripped):
            return True
    return False

def sanitize_quotes(quotes):
    return [q for q in quotes if not is_prompt_leak(q)]

def load_env():
    env = {}
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#'):
                    if '=' in line:
                        k, v = line.split('=', 1)
                        env[k.strip()] = v.strip().strip('"\'')
    return env

def extract_front_matter(text):
    """提取 YAML front matter 中的 title"""
    m = re.search(r'^---\s*\n.*?^title:\s*"(.+?)"', text, re.MULTILINE | re.DOTALL)
    return m.group(1) if m else ""

def strip_front_matter(text):
    """删除 YAML front matter"""
    return re.sub(r'^---.*?---\n*', '', text, flags=re.DOTALL).strip()

def md_to_tg_html(md_text):
    """将 Markdown 转成 Telegram HTML（安全，不会解析错误）"""
    # 占位符系统
    _ph = {}
    _cnt = [0]
    def _save(content):
        _cnt[0] += 1
        key = f"\x00PH{_cnt[0]:04d}\x00"
        _ph[key] = content
        return key

    text = md_text

    # 1. 保护代码块
    text = re.sub(r'```(\w*)\n(.*?)```', lambda m: _save(f"<pre>{html.escape(m.group(2))}</pre>"), text, flags=re.DOTALL)
    # 2. 保护行内代码
    text = re.sub(r'`([^`]+)`', lambda m: _save(f"<code>{html.escape(m.group(1))}</code>"), text)
    # 3. 粗体 **text**
    text = re.sub(r'\*\*(.+?)\*\*', lambda m: _save(f"<b>{html.escape(m.group(1))}</b>"), text)
    # 4. 斜体 *text*
    text = re.sub(r'(?<!\*)\*(?!\*)([^*]+?)(?<!\*)\*(?!\*)', lambda m: _save(f"<i>{html.escape(m.group(1))}</i>"), text)
    # 5. 链接 [text](url)
    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', lambda m: _save(f'<a href="{html.escape(m.group(2))}">{html.escape(m.group(1))}</a>'), text)
    # 6. 引用块
    text = re.sub(r'^>\s*(.+)$', lambda m: _save(f"<blockquote>{html.escape(m.group(1))}</blockquote>"), text, flags=re.MULTILINE)

    # 7. 转义剩余所有 HTML
    text = html.escape(text)

    # 8. 恢复占位符
    for key, content in sorted(_ph.items(), key=lambda x: x[0], reverse=True):
        text = text.replace(key, content)

    return text

def _close_tags(text):
    """补全末尾未闭合的标签——支持截断标签（如文本以 <pre 结尾）"""
    # 先处理截断的标签：文本末尾可能以 <tag 或 </tag 结尾
    # 移除末尾的截断标签
    text = re.sub(r'</?\w+[^>]*$', '', text)
    
    TAG = re.compile(r'<(/?)(\w+)[^>]*>')
    stack = []
    for m in TAG.finditer(text):
        is_close = m.group(1) == '/'
        tag = m.group(2).lower()
        if tag in ('br', 'hr', 'img', 'input', 'meta', 'link'):
            continue
        if is_close:
            if stack and stack[-1] == tag:
                stack.pop()
        else:
            stack.append(tag)
    result = text
    for tag in reversed(stack):
        result += f'</{tag}>'
    return result


def split_safe(html_text, max_bytes=TG_MAX_BYTES):
    """安全分段，确保每个chunk的HTML标签完整闭合"""
    if len(html_text.encode('utf-8')) <= max_bytes:
        return [html_text]

    chunks = []
    pos = 0
    total = len(html_text)

    while pos < total:
        # 二分法找字节边界
        lo, hi = pos + 1, min(pos + max_bytes + 200, total)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if len(html_text[pos:mid].encode('utf-8')) <= max_bytes:
                lo = mid
            else:
                hi = mid - 1
        best = lo

        # 从best往前找能保持标签完整的位置（优先换行符前）
        found = False
        for cut in range(best, pos, -1):
            segment = html_text[pos:cut]
            # 跳过以 < 或 <tag 结尾的切分点
            tail = segment.rstrip()
            if re.search(r'</?\w*$', tail):
                continue
            TAG = re.compile(r'<(/?)(\w+)[^>]*>')
            stack = []
            ok = True
            for m in TAG.finditer(segment):
                is_close = m.group(1) == '/'
                tag = m.group(2).lower()
                if tag in ('br', 'hr', 'img', 'input', 'meta', 'link'):
                    continue
                if is_close:
                    if stack and stack[-1] == tag:
                        stack.pop()
                    else:
                        ok = False
                        break
                else:
                    stack.append(tag)
            if ok and len(stack) == 0 and cut > pos:
                chunks.append(segment)
                pos = cut
                found = True
                break

        if not found:
            # 保底：切在best处，补全未闭合标签
            segment = html_text[pos:best]
            chunks.append(_close_tags(segment))
            pos = best

    if len(chunks) > 1:
        chunks = [f"({i+1}/{len(chunks)}) {chunk}" for i, chunk in enumerate(chunks)]

    return chunks

def send_wecom(text, bot_key):
    """推送 Markdown 到企业微信群机器人"""
    url = f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={bot_key}"
    payload = {
        "msgtype": "markdown",
        "markdown": {"content": text[:4000]}  # 4096 字节上限，留余量
    }
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode('utf-8')
            result = json.loads(body)
            if result.get('errcode') == 0:
                return {"ok": True}
            else:
                return {"ok": False, "error": result.get('errmsg', '')}
    except Exception as e:
        return {"ok": False, "error": str(e)[:100]}


def send_telegram(text, title="", bot_token="", chat_id=""):
    """发送通知到 Telegram（通过 SOCKS5 代理）"""
    import socks as _socks
    orig_socket = socket.socket if hasattr(socket, 'socket') else None
    _socks.set_default_proxy(
        _socks.SOCKS5, "192.168.10.75", 7897,
    )
    socket.socket = _socks.socksocket

    try:
        safe_html = md_to_tg_html(text)

        if title:
            full_text = f"<b>{html.escape(title)}</b>\n\n{safe_html}"
        else:
            full_text = safe_html

        chunks = split_safe(full_text)

        results = []
        for chunk in chunks:
            url = TELEGRAM_API.format(token=bot_token)
            payload = {
                'chat_id': chat_id,
                'text': chunk,
                'parse_mode': 'HTML',
                'disable_web_page_preview': False,
            }
            data = json.dumps(payload).encode('utf-8')
            req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'}, method='POST')

            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    body = resp.read().decode('utf-8')
                    result = json.loads(body)
                    if result.get('ok'):
                        results.append({"ok": True})
                    else:
                        results.append({"ok": False, "error": result.get('description', '')})
            except urllib.error.HTTPError as e:
                err = e.read().decode('utf-8', errors='replace')
                results.append({"ok": False, "error": f"HTTP {e.code}: {err[:100]}"})
            except Exception as e:
                results.append({"ok": False, "error": str(e)[:100]})
    finally:
        if orig_socket is not None:
            socket.socket = orig_socket

    return results

def main():
    env = load_env()
    bot_token = env.get('TELEGRAM_BOT_TOKEN', '')
    chat_id = env.get('TELEGRAM_CHAT_ID', '')

    if not bot_token or not chat_id:
        print("错误: ~/.env_wx 中未配置 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID")
        sys.exit(1)

    if len(sys.argv) < 2:
        print(f"用法: python3 {sys.argv[0]} article.md [--telegram]")
        sys.exit(1)

    input_path = sys.argv[1]
    if not os.path.exists(input_path):
        print(f"错误: 文件不存在 -> {input_path}")
        sys.exit(1)

    with open(input_path, 'r') as f:
        raw = f.read()

    title = extract_front_matter(raw)
    body = strip_front_matter(raw)

    # 从 body 提取金句（> 开头的引用块）
    raw_quotes = re.findall(r'>\s*(.+?)(?:\n\n|\n$|$)', body)
    # 或者找 **金句** 下方的内容
    if not raw_quotes:
        m = re.search(r'\*\*金句\*\*(.*?)$', body, re.DOTALL)
        if m:
            raw_quotes = [line.strip().lstrip('> ') for line in m.group(1).strip().split('\n') if line.strip()]

    # Prompt Leak 过滤
    raw_quotes = sanitize_quotes(raw_quotes)

    # 判断原生引用块是否"像样"：至少有3条且每条≥15字且不是AI生成痕迹
    decent = (
        len(raw_quotes) >= 3
        and all(len(q) >= 15 for q in raw_quotes[:3])
        and not any(is_prompt_leak(q) for q in raw_quotes[:3])
    )

    if decent:
        quotes = raw_quotes[:3]
        print(f"  📝 使用原生引用块作为金句 ({len(quotes)}条)")
    else:
        fallback = build_fallback_quotes(body)
        if fallback:
            quotes = fallback[:3]
            print(f"  📝 自建金句 ({len(quotes)}条)")
        else:
            quotes = [SAFE_DEFAULT_QUOTE]
            print(f"  ⚠️ 无可用金句，使用默认文案")

    # 构建链接 (文章 slug 从文件名推断)
    slug = os.path.splitext(os.path.basename(input_path))[0]
    post_url = f"https://zhao818.github.io/world-corner-blog/posts/{slug}/"

    summary_parts = []
    if quotes:
        summary_parts.append("📌 金句")
        for q in quotes[:3]:
            stripped = q.strip().lstrip('> ')
            if stripped:
                summary_parts.append(f"  {stripped}")
    summary_parts.append("")
    summary_parts.append(f"🔗 全文: {post_url}")

    summary = "\n".join(summary_parts)

    # 推 Telegram
    print(f"📤 推送摘要至 Telegram ({chat_id})... ", end='', flush=True)
    tg_results = send_telegram(summary, title=title, bot_token=bot_token, chat_id=chat_id)

    # 推企业微信群（推文章群）
    wx_key = env.get('WXWORK_BOT_KEY_ARTICLE', '')
    if wx_key:
        print("📤 推送摘要至企业微信群... ", end='', flush=True)
        # 企业微信 Markdown 格式：可以用 [文字](url) 可点击链接
        wx_md = f"**{title}**\n"
        if quotes:
            for q in quotes[:3]:
                stripped = q.strip().lstrip('> ')
                if stripped:
                    wx_md += f"> {stripped}\n"
        wx_md += f"\n🔗 [全文链接]({post_url})"
        wx_result = send_wecom(wx_md, wx_key)
        wx_ok = wx_result.get('ok', False)
        if wx_ok:
            print("✅ 已推送")
        else:
            print(f"❌ {wx_result.get('error', '')}")

    ok = sum(1 for r in tg_results if r.get('ok'))
    fail = sum(1 for r in tg_results if not r.get('ok'))

    if fail == 0:
        print(f"✅ 已推送")
    else:
        print(f"\n⚠️ {ok}/{len(tg_results)} 段成功")
        for r in tg_results:
            if not r.get('ok'):
                print(f"   ❌ {r.get('error', '')}")

if __name__ == '__main__':
    main()
