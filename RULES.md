# 🌐 World Corner — 架构约束与工程宪法

> 本文档是 AI 与人类开发者共同的契约。
> 每次分析与修改此项目前，**必须优先读取本文档**。
> 任何对核心架构的变更必须同步更新本文档。

---

## §1 项目标识

| 项目 | 值 |
|------|-----|
| 名称 | World Corner Newsletter / 世界一隅 |
| 仓库 | `~/world-corner-blog/` |
| 发布引擎 | `~/world-corner/publish_newsletter.py` |
| 创作引擎 | `~/world-corner-crew.py`（CrewAI 异构对抗工作流） |
| 博客框架 | Hugo + PaperMod (main/docs legacy) |
| 域名 | `https://zhao818.github.io/world-corner-blog/` |

### §1.1 异构对抗架构

系统核心使用 **异构模型对抗** 进行文章创作：

| 角色 | 模型 | Provider | Temperature |
|------|------|----------|-------------|
| Observer（现象捕获者） | DeepSeek | `api.deepseek.com` | 0.5 |
| Philosopher（系统哲学家） | DeepSeek | `api.deepseek.com` | 0.7 |
| Editor（毒舌主编） | **Qwen-Plus** | `dashscope.aliyuncs.com`（阿里云） | 0.3 |
| Publisher（物理分发中枢） | DeepSeek | `api.deepseek.com` | default |

Editor 跨模型异构（Qwen）是核心特性，能在评审中发现同模型自博弈无法捕捉的语感漏洞。

### §1.1.1 对抗流水线

```
Observer（双向采集）→ Philosopher（初稿 + 自检三问）
    → Editor（六维毒舌评审，温度递增）
        ├── 通过（≥8.0 且反常识洞察力≥6.0）→ Publisher
        └── 驳回 → Philosopher（回应驳回 + 换叙事模板重写）→ Editor（更严评审）
```

### §1.1.2 六维评分体系

| 维度 | 1分极差 | 8分合格 | 10分理想 |
|------|--------|--------|---------|
| 隐喻自然度 | 生硬贴标签 | 与叙事融为一体 | 忘记这是隐喻 |
| 情绪克制度 | 鸡汤煽情 | 克制精准 | 冷酷的精确 |
| 冷峻底噪 | 说教腔 | 通透不说教 | 系统日志般精准 |
| 结构完整性 | 散乱碎片 | 坡度自然收束 | 精密不可删减 |
| 反常识洞察力 | 同义反复 | 颠覆直觉 | 世界观微调 |
| 表达多样性 | 雷同前文 | 实质变化 | 全新视角 |

硬性门槛：反常识洞察力 < 6.0 不得通过，即使其他维度满分。

### §1.1.3 驳回温度递增

| 轮次 | 策略 |
|------|------|
| 第1轮 | 高标准但相对温和，评分区间 7.5-9.0 |
| 第2轮 | 更挑剔，评分区间 7.0-8.5（应比上一轮低 0.5） |
| 第3轮 | 极严标准，评分上限 7.5 |

### §1.1.4 辩论机制

Editor 驳回后，Philosopher 先不重写，而是输出"回应驳回"注释——
指明哪些驳回有理、哪些不理解、哪些要求互相矛盾。
然后才进入重写阶段（必须使用和上一版不同的叙事模板）。

### §1.1.5 叙事模板库

为防止文章结构雷同，每次写作从以下模板中选取：

1. **问题驱动型**：尖锐问题 → CS概念 → 案例解剖 → 反向质疑 → 行动框架
2. **概念驱动型**：CS概念深解 → 映射现象 → 多切面 → 回到概念局限
3. **故事驱动型**：人物细节切入 → 逐层CS隐喻 → 多案例并置 → 普遍规律
4. **时间线驱动型**：历史到当代演进 → 每节点CS概念 → 揭示模式
5. **对抗型**：主流观点 → CS拆解漏洞 → 反直觉真相 → 替代框架

### §1.2 URL Slug 生成规范

必须生成**简短英文 kebab-case slug**，禁止使用中文原文作为文件名/URL。

- 由 `slugify()` 函数调用 DeepSeek 自动从主题生成 3-5 个单词的 slug
- 降级策略：提取主题中的英文词汇拼凑
- slug 长度限制：≤ 40 字符
- 示例：`social-memory-leak`（而非「为什么我们需要切断无意义的社交」）

---

## §2 发布链（不可逆顺序 + 自动触发）

每次文章发布成功后，**必须按以下顺序执行全部环节**，不得跳过：

```
① Git push (main + docs)  →  ② Telegram   →  ③ 企业微信群  →  ④ Newsletter
```

### §2.1 自动触发（CrewAI --publish）

使用 `~/world-corner-crew.py --publish` 时，系统在 Editor 通过（评分 ≥ 8.0）后自动执行整条发布链：

1. 生成英文 kebab-case slug → 创建 frontmatter → 写入 `~/world-corner-blog/content/posts/{slug}.md`
2. `hugo --gc --minify --buildFuture` 本地构建
3. `rm -rf docs && cp -r public docs` → `git push origin main`
4. `md2wechat.py {slug}.md --telegram`（TG + 企微同步推送）
5. `publish_newsletter.py --cron`（Newsletter 分发）

无需手动干预，Editor 通过即触发全链路。

---

## §3 WxPusher 微信推送规范

### §3.1 HTML 模板结构（不可修改）

```html
<b>【世界一隅】系统更新提示</b><br><br>
<blockquote style="color: #666; border-left: 4px solid #ccc; padding-left: 10px; margin-left: 0;">
  {article_hook}
</blockquote><br>
新文《<b>{title}</b>》已重构完毕并上链。<br><br>
<a href="{article_url}">👉 点击此处，进入低底噪阅读空间</a>
```

### §3.2 硬性约束

| # | 规则 | 违反后果 |
|---|------|---------|
| 1 | `contentType` 必须为 `2` (HTML) | 微信端渲染为纯文本 |
| 2 | 模板必须包含全部三个变量 `{article_hook}`, `{title}`, `{article_url}` | 推送内容不完整 |
| 3 | `{article_hook}` 必须从文章的 `>` 引用块中动态提取第一条，不得硬编码 | 失去每篇文章的独特性 |
| 4 | `blockquote` 组件（含 `border-left: 4px solid #ccc` 样式）为必须 | 微信端失去视觉层级 |
| 5 | 绝对不允许回退为纯 `<p>` 元素或无样式的纯文本 | 推送质量降级 |

### §3.4 summary 字段动态化

WxPusher 的 `summary` 字段控制消息列表的显示标题。必须动态注入文章标题：

```python
payload["summary"] = f"世界一隅 | {title}"
```

禁止硬编码固定字符串（如旧的 `"世界一隅：新文发布"`），否则所有推送在消息列表中显示为同一行文字，用户无法区分。

两处位置：
- `wxpush_topic()` — 主推送函数（contentType=2, HTML）
- `wxpush_test()` — 单点测试函数（contentType=1, 纯文本）

```python
# publish_newsletter.py 中 scan_posts() 已内置 extract_quotes()
# 调用 wxpush_topic() 时：
quotes = article.get("quotes", [])
article_hook = quotes[0] if quotes else ""  # 仅传空字符串，由 wxpush_topic 降级为默认值
```

---

## §4 Newsletter 邮件模板规范

### §4.1 品牌色

| 元素 | 值 |
|------|-----|
| 背景 | `#1a1a2e` |
| 强调色/按钮 | `#4e54c8` |
| 正文文字 | `#a0a0b8` |
| 署名 | `World Corner · 自动化发信系统` |

### §4.2 金句布局

1+2 结构：破冰句（大号斜体）+ 两条深度支撑（左边框缩进）。

### §4.3 MIME

`multipart/alternative`（text/plain fallback + text/html primary），全程 UTF-8。

---

## §5 基础设施约束

### §5.1 Hugo 构建

```bash
# 必须使用 --buildFuture，否则 date 接近当前时间的文章会被静默过滤
hugo --gc --minify --buildFuture
```

### §5.2 Pages 部署

- 模式：`legacy`（非 workflow）
- 源：`main` 分支，`/docs` 目录
- API token：`~/.config/world-corner/.github_token`（classic token, repo scope）

### §5.3 代理

| 目标 | 代理 | 端口 |
|------|------|------|
| Telegram API | `192.168.10.85` | `7897` (SOCKS5) |
| Gmail SMTP | `192.168.10.85` | `7897` (SOCKS5, via pysocks) |
| 企业微信 API | 直连 | 不需要代理 |
| GitHub | SSH (已配置) | 不需要代理 |

---

## §6 首次接入引导

如果你是 AI 代理或新开发者，首次接触此项目时请执行：

```bash
# 1. 读取本文档
cat ~/world-corner/RULES.md

# 2. 验证当前状态
python3 ~/world-corner/publish_newsletter.py --test   # SMTP 连通性测试
python3 ~/world-corner/publish_newsletter.py --list    # 查看文章分发状态

# 3. 确认前置依赖
which hugo python3 git
ssh -T git@github.com  # 确认 SSH 认证通过
```

---

> **最后一条法则——**
> 如果未来有 AI 或开发者觉得这些规则"过时了"想重写：
> 请先问自己：你比构建这套系统的数千次失败迭代更懂它吗？
> 如果不是，**先跑测试，不要直接改代码**。
