# 世界一隅 — 自动化发布流水线

> **World Corner Automation Pipeline** — 从创意到发布的 AI 驱动全链路

"世界一隅" 是一份中文独立 newsletter，探索计算机科学与现实世界现象的隐喻关系。本项目提供从**内容创作**、**质量评审**到**多渠道发布**、**订阅者管理**的完整自动化流水线。

---

## 架构概览

核心引擎基于 **CrewAI 多智能体对抗工作流**，四位 Agent 围绕同一主题进行异构模型博弈：

```
Observer (现象捕获者)  →  Philosopher (系统哲学家)
        │                          │
        │  素材 + 矛盾点            │  初稿 + 自检三问
        │                          │
        └──────────┬───────────────┘
                   ▼
            Editor (毒舌主编)  ←── 跨模型异构 (Qwen-Plus)
                   │
         ┌─────────┴─────────┐
         ▼                   ▼
      通过 (≥8.0)         驳回 (<8.0)
         │                   │
         ▼                   ▼
   Publisher (发布)    Philosopher 重写
         │              (换叙事模板)
    ┌────┴────┐
    ▼    ▼    ▼
  Git  TG  邮件/微信
```

### 对抗流水线特点

| 角色 | 模型 | 温度 | 职责 |
|------|------|------|------|
| **Observer** | DeepSeek | 0.5 | 双向采集现象与矛盾 |
| **Philosopher** | DeepSeek | 0.7 | 建立 CS 隐喻，创作初稿 |
| **Editor** | **Qwen-Plus** (阿里云) | 0.3 | 六维毒舌评审，跨模型异构 |
| **Publisher** | DeepSeek | default | 物理分发中枢 |

Editor 使用**阿里云通义千问（Qwen-Plus）**而非 DeepSeek，形成真正的异构对抗——同一模型家族的自博弈无法捕捉的语感漏洞，跨模型评审能发现。

### 六维评分体系

| 维度 | 说明 |
|------|------|
| 隐喻自然度 | CS 概念与叙事的融合程度 |
| 情绪克制度 | 避免鸡汤煽情，追求克制精准 |
| 冷峻底噪 | 通透不说教，"系统日志般"的语调 |
| 结构完整性 | 破冰→纵深→收束的坡度自然 |
| 反常识洞察力 | **硬性门槛 ≥ 6.0**，颠覆直觉的能力 |
| 表达多样性 | 与历史文章的结构差异 |

### 迭代驳回机制

- 第 1 轮：高标准温和评审，评分区间 7.5–9.0
- 第 2 轮：更挑剔，评分递减 0.5
- 第 3 轮：极严标准，评分上限 7.5
- Philosopher 驳回后先"回应驳回"再切换叙事模板重写

---

## 文件说明

### `world-corner-crew.py` — 赛博董事会 (核心引擎)

CrewAI 四智能体对抗生成工作流。用法：

```bash
# 基本创作
./world-corner-crew.py "社交媒体的记忆泄漏"

# 指定最大迭代轮次
./world-corner-crew.py "社交媒体的记忆泄漏" --max-rounds 3

# 创作 + 全链路发布（Editor 通过后自动触发）
./world-corner-crew.py "社交媒体的记忆泄漏" --publish
```

`--publish` 模式在 Editor 通过 (≥8.0) 后自动执行：生成 slug → 写 Hugo 文章 → Git push → Telegram/微信推送 → Newsletter 分发。

### `publish_newsletter.py` — 邮件发送引擎

SMTP 直连（支持 SOCKS5 代理）的 newsletter 分发系统：

```bash
# SMTP 连通性测试
python3 publish_newsletter.py --test

# 查看文章分发状态
python3 publish_newsletter.py --list

# 手动发送指定文章
python3 publish_newsletter.py --slug social-memory-leak

# cron 模式：扫描新文章并群发订阅者
python3 publish_newsletter.py --cron

# 添加订阅者
python3 publish_newsletter.py --add-sub email@example.com
```

- 自动去重：`sent_history.log` 确保同人同文不发第二次
- SOCKS5 代理支持（Gmail SMTP 需经代理）
- `multipart/alternative` MIME 格式（text/plain + text/html）
- 品牌色：`#1a1a2e` 背景 / `#4e54c8` 强调色

### `md2wechat.py` — Markdown → Telegram/微信 推送

将 Markdown 文章转换为 Telegram HTML 格式并推送：

```bash
# 仅格式化输出
python3 md2wechat.py article.md

# 推送到 Telegram
python3 md2wechat.py article.md --telegram

# 同时推送 Telegram + 企业微信
python3 md2wechat.py article.md --telegram --wecom
```

- Telegram API 消息分片（4096 字节限制自动拆分）
- 企业微信机器人 webhook 支持
- 前端 YAML frontmatter 解析
- Prompt Leak 安全拦截：自动检测并过滤 Agent 指令泄漏

### `scrape_subscribers.py` — 订阅者抓取

从 GitHub Discussions (Giscus) 评论中自动提取订阅暗号：

```bash
# 扫描新订阅者并自动录入
python3 scrape_subscribers.py

# 只扫描不录入（预览模式）
python3 scrape_subscribers.py --dry-run

# 发送欢迎邮件给新订阅者
python3 scrape_subscribers.py --welcome
```

- GitHub GraphQL API 获取 Discussion 评论
- 正则匹配 `订阅：邮箱` 暗号
- 自动去重并调用 `publish_newsletter.py --add-sub` 录入

### `RULES.md` — 工程宪法

项目的架构约束文档，是 AI Agent 与人类开发者共同的契约。任何对核心架构的变更必须同步更新此文档。

---

## 技术栈

| 类别 | 技术 |
|------|------|
| **语言** | Python 3 |
| **Agent 框架** | [CrewAI](https://github.com/crewAIInc/crewAI) |
| **LLM** | DeepSeek (api.deepseek.com) + Qwen-Plus (阿里云 DashScope) |
| **分发** | Gmail SMTP (SOCKS5), Telegram Bot API, 企业微信 Webhook, WxPusher |
| **博客** | Hugo + PaperMod, GitHub Pages |
| **订阅管理** | GitHub GraphQL API + Giscus Discussions |

---

## 安装

### 前置要求

```bash
# 系统依赖
sudo apt install python3 python3-pip hugo git

# 确认 Git SSH 已配置
ssh -T git@github.com
```

### 安装 Python 依赖

```bash
git clone https://github.com/zhao818/world-corner.git
cd world-corner
pip3 install -r requirements.txt
```

### 环境变量配置

在 `~/.config/world-corner/` 或项目目录下创建 `.env` 文件：

```bash
# 必需：DeepSeek API Key（Observer + Philosopher + Publisher）
DEEPSEEK_API_KEY=sk-your-deepseek-key

# 必需：阿里云 DashScope API Key（Editor 异构对抗）
ALIYUN_API_KEY=sk-your-aliyun-key

# SMTP 配置（Newsletter 发送）
SMTP_USER=your@gmail.com
SMTP_PASSWORD=your-app-password

# Telegram Bot 配置（md2wechat.py）
TG_BOT_TOKEN=your-bot-token
TG_CHAT_ID=your-chat-id

# 企业微信机器人 Key（md2wechat.py）
WECOM_BOT_KEY=your-wecom-key

# WxPusher 配置（publish_newsletter.py 微信推送）
WXPUSHER_APP_TOKEN=your-wxpusher-token
WXPUSHER_TOPIC_ID=your-topic-id
```

### 其他配置文件

| 文件 | 路径 | 说明 |
|------|------|------|
| GitHub Token | `~/.config/world-corner/.github_token` | Classic token，repo scope |
| 订阅者列表 | `~/.config/world-corner/subscribers.json` | 自动生成 |
| 发送历史 | `~/.config/world-corner/sent_history.log` | 自动生成 |

---

## 编码注意事项

### 中文内容的 JSON 序列化

处理中文内容时必须使用 `ensure_ascii=False` 以确保 JSON 输出可读的中文而非 Unicode 转义序列：

```python
# ✅ 正确：中文直接输出
json.dumps(data, ensure_ascii=False, indent=2)

# ❌ 错误：中文会变成 \uXXXX 转义序列
json.dumps(data, indent=2)
```

项目中的所有 JSON 序列化（文章 frontmatter 解析、订阅者导出、状态持久化）均使用 `ensure_ascii=False`。

### UTF-8 编码

所有文件读写操作均使用 `encoding="utf-8"` 参数，确保中文字符正确处理：

```python
with open(path, "w", encoding="utf-8") as f:
    f.write(content)
```

---

## 发布链（自动触发）

`--publish` 模式下，Editor 通过后自动执行不可逆的发布链：

```
① Git push (main 分支, Hugo 构建到 /docs)
  → ② Telegram 推送
    → ③ 企业微信群推送
      → ④ Newsletter 邮件分发
```

---

## 许可证

MIT License

---

> **最后一条法则** — 如果你觉得这些规则过时了想重写：请先问自己，你比构建这套系统的数千次失败迭代更懂它吗？如果不是，**先跑测试，不要直接改代码**。
