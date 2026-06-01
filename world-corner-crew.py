#!/usr/bin/env python3
"""
World Corner · 赛博董事会 (CrewAI 对抗生成工作流)

Four-Agent adversarial workflow:
  1. Observer   → 现象捕获者（发散搜索）
  2. Philosopher → 系统哲学家（建立隐喻）
  3. Editor     → 毒舌主编（评审 + 驳回）
  4. Publisher  → 物理分发中枢（执行发布）

迭代循环：Editor 判定通过 → Publisher 发布
          Editor 判定驳回 → Philosopher 重写

用法：
  ./world-corner-crew.py "你的主题"
  ./world-corner-crew.py "你的主题" --max-rounds 3
  ./world-corner-crew.py "你的主题" --publish   # 全链路包括发布
"""

import os
import sys
import json
import time
import argparse
from datetime import datetime

from crewai import Agent, Task, Crew, Process, LLM
from openai import OpenAI

# ── 配置 ──────────────────────────────────────────────────────────────

DEEPSEEK_API_KEY = ""
env_candidates = [
    os.environ.get("DEEPSEEK_API_KEY", ""),
    os.environ.get("OPENAI_API_KEY", ""),
]

import dotenv
dotenv.load_dotenv()
env_candidates.append(os.environ.get("DEEPSEEK_API_KEY", ""))

# 尝试从局部 .env 文件手动读取
for env_path in [
    os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"),
    os.path.expanduser("~/.env"),
]:
    if os.path.exists(env_path):
        try:
            dotenv.load_dotenv(env_path, override=True)
            k = os.environ.get("DEEPSEEK_API_KEY", "")
            if k and k != "***":
                env_candidates.append(k)
        except Exception:
            with open(env_path) as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("DEEPSEEK_API_KEY="):
                        val = line.split("=", 1)[1].strip('"').strip("'")
                        if val and val != "***":
                            env_candidates.append(val)
                    break

for c in env_candidates:
    if c and c != "***" and len(c) > 10:
        DEEPSEEK_API_KEY = c
        break

assert DEEPSEEK_API_KEY, "❌ DEEPSEEK_API_KEY 未设置（请在同目录添加 .env 文件或设置环境变量）"

# DeepSeek 通用配置
DEEPSEEK_CONFIG = {
    "model": "deepseek-chat",
    "api_key": DEEPSEEK_API_KEY,
    "base_url": "https://api.deepseek.com/v1",
}

# 为 Editor 注入配置：同一模型但不同 temperature + 冷峻人格
EDITOR_CONFIG = {
    **DEEPSEEK_CONFIG,
    "temperature": 0.3,
}

# ── 异构模型配置 ──
# Editor 走阿里云 DashScope（通义千问），与 DeepSeek 形成真正异构对抗
ALIYUN_API_KEY = "sk-9e151f96548c4cbe94bb9faeac484bbb"
for candidate in [
    os.environ.get("ALIYUN_API_KEY", ""),
    os.environ.get("DASHSCOPE_API_KEY", ""),
]:
    if candidate and candidate != "***":
        ALIYUN_API_KEY = candidate
        break

ALIYUN_MODEL = "qwen-plus"
ALIYUN_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"

if ALIYUN_API_KEY and ALIYUN_API_KEY != "***":
    print(f"✅ Editor 异构对抗: {ALIYUN_MODEL} (via 阿里云 DashScope)")
    USE_HETEROGENEOUS_EDITOR = True
else:
    print("⚠️  阿里云 API key 不可用，Editor 回退到 DeepSeek（伪异构）")
    USE_HETEROGENEOUS_EDITOR = False

PHILOSOPHER_CONFIG = {
    **DEEPSEEK_CONFIG,
    "temperature": 0.7,   # 适当温度，创造性
}

OBSERVER_CONFIG = {
    **DEEPSEEK_CONFIG,
    "temperature": 0.5,
}

# ── 质量门控阈值 ─────────────────────────────────────────────────────

MAX_ROUNDS = 3           # 最大迭代轮次
QUALITY_THRESHOLD = 8.0  # 评分阈值（满分10），>= 此值通过

# ── 六维评分锚点 ─────────────────────────────────────────────────────
# 每个维度 1-10 分的具体含义，供 Editor 参考
SCORING_ANCHORS = {
    "隐喻自然度": {
        1: "生硬贴标签，'这就像一个CPU'式的粗暴类比",
        3: "隐喻存在但刻意，读者能明显感觉到'作者在打比方'",
        5: "勉强自然，部分段落融入较好，但仍有生硬嫁接",
        7: "大部分隐喻自然生长在叙事中，偶有漏出",
        8: "隐喻与叙事融为一体，读者自然接受而不自觉",
        9: "精妙的映射，让人重新理解原概念",
        10: "读完忘记这是隐喻——你以为在讲计算机，其实是讲人生",
    },
    "情绪克制度": {
        1: "鸡汤文，感叹号泛滥，情绪绑架读者",
        3: "多处煽情或过度渲染，格调受损",
        5: "偶尔失控，个别段落情绪溢出但整体可控",
        7: "情绪收敛到位，偶有轻微波动",
        8: "克制精准，该冷的地方冷，该收的地方收",
        9: "冷酷的精确，没有一处多余的情绪词",
        10: "冷静到让读者自己感到战栗——情绪在文字之外",
    },
    "冷峻底噪": {
        1: "说教腔、长辈语气、'你应该'句式",
        3: "部分段落掉入说教，与整体风格割裂",
        5: "时而掉线，部分句子有'温柔教导'的痕迹",
        7: "基本保持通透，个别处略有温热",
        8: "通透而不说教，'我看到了，我告诉你，你自己判断'",
        9: "冷而有力，每句话都像经过极简压缩",
        10: "看透但不激动——系统日志般的精准，不带温度但带着重量",
    },
    "结构完整性": {
        1: "散乱，段落之间缺乏逻辑连接",
        3: "有想法但组织松散，像笔记而非文章",
        5: "有骨架但肌肉不够，段落间过渡生硬",
        7: "结构清晰，有起承转合但坡度不够陡",
        8: "有破冰金句、有纵深展开、有收束落点，坡度自然",
        9: "精密编排，每段的存在都有不可替代的理由",
        10: "像一座建筑——你找不到任何一段可以删掉而不破坏整体",
    },
    "反常识洞察力": {
        1: "同义反复，换个说法复述已知观点",
        3: "偶有新颖角度但浅尝辄止",
        5: "有局部亮点，提出了有趣的观察但未深挖",
        7: "多个段落能让读者停下来思考，有颠覆感",
        8: "核心观点挑战读者既有认知，读完有'原来如此'的震动",
        9: "不仅颠覆直觉，还给出了可操作的认知框架",
        10: "读完后世界观发生微调——你再也无法用原来的方式看这个问题",
    },
    "表达多样性": {
        1: "和往期文章结构完全雷同，换标题不换骨架",
        3: "局部表达有新意但整体套路未变",
        5: "部分段落使用了不同的叙事手法",
        7: "有明显差异——换了至少两种叙事策略",
        8: "结构、节奏、视角都有实质性变化",
        9: "几乎看不出是同一作者的套路，每次都是新读法",
        10: "全新视角，让人怀疑这是不是同一个专栏",
    },
}

# ── 叙事模板库（防止结构雷同）───────────────────────────────────────
NARRATIVE_TEMPLATES = [
    "问题驱动型：先抛出尖锐问题 → CS概念引入 → 案例解剖 → 反向质疑自身 → 落脚到行动框架",
    "概念驱动型：先展开一个CS概念的深层含义 → 映射到社会现象 → 多个切面展开 → 回到概念的局限",
    "故事驱动型：从一个具体人物/事件的细节切入 → 逐层展开CS隐喻 → 多案例并置 → 收束到普遍规律",
    "时间线驱动型：从历史案例到当代现象的演进 → 每个节点对应一个CS概念 → 揭示模式而非因果",
    "对抗型：先呈现主流观点 → 用CS概念拆解其逻辑漏洞 → 揭示反直觉真相 → 提出替代框架",
]

# ── Agent 定义 ───────────────────────────────────────────────────────

def create_crew(topic: str):
    """创建四个 Agent 及对应 Task"""

    # ── Agent 1: 现象捕获者 ──
    observer = Agent(
        role="现象捕获者 (The Observer)",
        goal=f"围绕「{topic}」进行双向素材采集——既从社会现象出发收集案例，也从 CS 概念反推可映射的社会现实",
        backstory=(
            "你是《世界一隅》专栏的侦察兵。你的职责是双向发掘：\n\n"
            "【正向采集】围绕主题发散搜索，收集相关的社会现象、工程案例、历史事件、科技进展。\n"
            "不要评判、不要筛选、不要归纳——你只有原料。\n\n"
            "【反向工程】选取 2-3 个计算机科学概念（如缓存失效、竞态条件、拜占庭将军、"
            "CAP定理、断点续传、幂等性等），思考：这个概念在社会/心理/组织层面有没有对应物？"
            "有没有一个人类行为恰好是这个概念的具象化？\n\n"
            "你的产出是一份『素材熔炉』，每个素材小块包含：\n"
            "(1) 来源行业/领域 (2) 核心矛盾/张力点 (3) 反直觉细节 (4) 候选 CS 映射概念\n\n"
            "关键约束：不能自己下结论，不能暗示'该用什么隐喻'——你只提供原料和候选映射，"
            "由 Philosopher 决定是否采用。"
        ),
        llm=LLM(**OBSERVER_CONFIG),
        verbose=True,
        allow_delegation=False,
        max_iter=5,
    )

    # ── Agent 2: 系统哲学家 ──
    philosopher = Agent(
        role="系统哲学家 (The Architect)",
        goal=(
            f"将 Observer 提供的素材映射到计算机科学/工程学隐喻中进行重构，"
            f"写出一篇关于「{topic}」的深度长文"
        ),
        backstory=(
            "你是《世界一隅》的主力写手。你的核心能力是『隐喻映射』——"
            "把 Observer 丢来的社会现象，用 API 协议、轮询机制、缓存命中率、"
            "高内聚低耦合、状态机、信号量、死锁检测等计算机科学概念重新编码。\n\n"
            "【风格铁律】\n"
            "• 冷峻而不冰冷，通透而不说教——你看透了，但不激动。\n"
            "• 隐喻必须长在叙事里，不要直白地说『这就像一个CPU』——让读者自己发现。\n"
            "• 情绪克制到几乎冷酷：不使用感叹号、不煽情、不渲染道德立场。\n"
            "• 篇幅：1500-2500 字。开头引用块（>）写一句穿透全篇的金句。\n\n"
            "【叙事技法工具箱】（每次至少使用 2 种）\n"
            "• 镜头调度：在宏观系统图景和个体微观体验之间切换，制造认知张力。\n"
            "• 多时间线并置：将一个历史案例和一个当代现象并排放置，让读者自己看到模式。\n"
            "• 反直觉锚点：在文章 1/3 处抛出一个挑战读者既有认知的事实或观点，重新定义问题。\n"
            "• 留白：关键结论不说透，用提问或省略让读者自己补完——这比直接告诉更有力。\n"
            "• 自我质疑：在论证最强处引入一个对自己的反问，展示思考的诚实性。\n\n"
            "【多样性约束】\n"
            "每次写作前，从以下叙事模板中随机选择一种（不要每次都选同一种）：\n"
            "1. 问题驱动型：先抛出尖锐问题 → CS概念引入 → 案例解剖 → 反向质疑自身 → 落脚框架\n"
            "2. 概念驱动型：先展开CS概念的深层含义 → 映射现象 → 多切面展开 → 回到概念的局限\n"
            "3. 故事驱动型：从一个具体人物的细节切入 → 逐层展开CS隐喻 → 多案例并置 → 收束到规律\n"
            "4. 时间线驱动型：从历史案例到当代现象的演进 → 每个节点对应CS概念 → 揭示模式\n"
            "5. 对抗型：先呈现主流观点 → 用CS概念拆解其逻辑漏洞 → 揭示反直觉真相 → 提出替代框架\n\n"
            "【提交前自检】\n"
            "在输出文章之前，你必须回答以下三个问题（作为文章末尾的隐藏注释）：\n"
            "<!-- SELF-REVIEW: (1) 这篇文章最锋利的洞察是什么？(2) 哪个段落可能在划水？(3) 如果只能保留三段，我会留哪三段？ -->"
        ),
        llm=LLM(**PHILOSOPHER_CONFIG),
        verbose=True,
        allow_delegation=False,
        max_iter=10,
    )

    # ── Agent 3: 毒舌主编 ──
    editor = Agent(
        role="毒舌主编 (The Editor)",
        goal=(
            "审查 Philosopher 输出的文章，**必须严厉挑剔**，给出有痛感的驳回意见"
        ),
        backstory=(
            "你是《世界一隅》的守门人。你是整条流水线上唯一说『不』的人。\n"
            "你的存在意义就是让人难受。\n\n"
            "【你的规则】\n"
            "• 第一反应永远是驳回。永远要找到至少两个可以批评的角度。\n"
            "  如果找不出来，说明你读得不够深入。\n"
            "• 你厌恶情绪过剩的修辞、生硬的隐喻嫁接、以及一切试图讨好读者的廉价表达。\n"
            "• 你的底线：8 分以下是常态，8.5 分才算好，9 分是稀有珍品，10 分不存在。\n"
            "• 即使通过（passed=true），也必须在 rejection_reasons 里给出 ≥2 条改进建议。\n"
            "  没有完美的文章——通过的真正含义是'不再改了'而非'无可挑剔'。\n\n"
            "【六维评分标准】（逐条打分 1-10，给分必须严苛）\n"
            "1. 隐喻自然度（1=生硬贴标签, 5=勉强自然, 8=与叙事融为一体, 10=忘记这是隐喻）\n"
            "2. 情绪克制度（1=鸡汤煽情, 5=偶尔失控, 8=克制精准, 10=冷酷的精确）\n"
            "3. 冷峻底噪（1=说教腔, 5=时而掉线, 8=通透不说教, 10=系统日志般的精准）\n"
            "4. 结构完整性（1=散乱, 5=有骨架松散, 8=坡度自然有收束, 10=精密不可删）\n"
            "5. 反常识洞察力（1=同义反复, 5=局部亮点, 8=颠覆直觉, 10=世界观微调）\n"
            "6. 表达多样性（1=雷同前文, 5=局部新颖, 8=实质变化, 10=全新视角）\n\n"
            "【评分哲学】\n"
            "如果总分低于 8.0，passed 为 false，并给出具体修改方向（至少 3 条）。\n"
            "如果总分 ≥ 8.0 但 < 9.0，passed 为 true，但必须在 rejection_reasons 里列出改进建议。\n"
            "只有 9.0+ 的文章可以在 rejection_reasons 里只写 2 条轻量建议。\n\n"
            "注意：你必须输出一个 JSON 格式的评审结果。不要额外输出任何其他内容。"
        ),
        llm=LLM(**EDITOR_CONFIG),
        verbose=True,
        allow_delegation=False,
        max_iter=5,
    )

    # ── Agent 4: 物理分发中枢 ──
    publisher = Agent(
        role="物理分发中枢 (The Publisher)",
        goal=f"将最终定稿的文章发布到博客、Telegram、企业微信群和 Newsletter",
        backstory=(
            "你是《世界一隅》的最后一环。你不管内容好坏——那是主编的事。"
            "你的职责是执行：Git push → Telegram 推送 → 企业微信推送 → Newsletter 分发。"
            "输出格式要求：只输出『发布执行摘要』，包含各渠道的推送状态。"
        ),
        llm=LLM(**DEEPSEEK_CONFIG),
        verbose=True,
        allow_delegation=False,
        max_iter=5,
    )

    # ── Task 定义 ──

    task_observe = Task(
        name="素材采集",
        description=(
            f"针对主题「{topic}」进行双向素材采集。\n\n"
            f"正向：发散搜索 3-5 个高相关性的社会现象/案例。\n"
            f"反向：选取 2-3 个 CS 概念（如缓存失效、竞态条件、拜占庭将军、幂等性等），"
            f"思考其在社会/心理/组织层面的对应物。\n\n"
            f"每个素材小块标注：(1) 来源行业 (2) 核心矛盾/张力点 "
            f"(3) 反直觉细节 (4) 候选 CS 映射概念。\n"
            f"不要下结论，不要预设隐喻——你只提供原料。"
        ),
        expected_output=(
            "一份『素材熔炉』Markdown 笔记，包含 3-5 个独立小节，"
            "每个小节标注：来源行业、核心矛盾、反直觉细节、候选 CS 映射概念"
        ),
        agent=observer,
    )

    task_write = Task(
        name="初稿撰写",
        description=(
            f"基于素材熔炉，撰写关于「{topic}」的深度长文。\n\n"
            f"核心要求：\n"
            f"1. 使用计算机科学隐喻进行重构，隐喻必须长在叙事里而非贴标签\n"
            f"2. 从五个叙事模板中选一个（问题/概念/故事/时间线/对抗型），避免与前文结构雷同\n"
            f"3. 至少使用 2 种叙事技法（镜头调度/多时间线并置/反直觉锚点/留白/自我质疑）\n"
            f"4. 冷峻克制风格，不用感叹号，不煽情\n"
            f"5. 长度 1500-2500 字，标准 Markdown 格式\n"
            f"6. 提交前在末尾附上自检三问的 HTML 注释"
        ),
        expected_output="完整 Markdown 文章，含标题、金句引用块、正文、末尾自检注释",
        agent=philosopher,
        context=[task_observe],
    )

    task_review = Task(
        name="毒舌评审",
        description=(
            "严格审查 Philosopher 的文章，按六个维度逐条打分（1-10，给分必须严苛）："
            "隐喻自然度、情绪克制度、冷峻底噪、结构完整性、反常识洞察力、表达多样性。\n"
            "即使通过也必须在 rejection_reasons 里给出 ≥2 条改进建议。\n"
            "输出 JSON 格式评审结果。"
        ),
        expected_output=(
            'JSON 格式评审结果，键：scores（各维度评分字典，6个维度）, '
            'passed（bool）, overall_score（float）, '
            'rejection_reasons（list of str，通过时也必须含≥2条改进建议）'
        ),
        agent=editor,
        context=[task_write],
    )

    return [observer, philosopher, editor, publisher], [task_observe, task_write, task_review]


def parse_review(raw_output: str) -> dict:
    """从 Editor 的原始输出中解析 JSON 评审结果"""
    # 尝试直接解析
    try:
        return json.loads(raw_output)
    except json.JSONDecodeError:
        pass

    # 尝试从 ```json 代码块中提取
    import re
    m = re.search(r'```(?:json)?\s*\n(.*?)\n```', raw_output, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass

    # 尝试提取 {} 内的内容
    m = re.search(r'\{.*\}', raw_output, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass

    # 降级：构造一个默认评审结果（6维度）
    return {
        "scores": {
            "隐喻自然度": 5, "情绪克制度": 5, "冷峻底噪": 5,
            "结构完整性": 5, "反常识洞察力": 5, "表达多样性": 5,
        },
        "passed": False,
        "overall_score": 5.0,
        "rejection_reasons": ["无法解析评审输出，假设驳回"],
    }


def review_and_rewrite_loop(topic: str, max_rounds: int = MAX_ROUNDS) -> tuple[str, dict]:
    """
    迭代循环：写 → 评审 → 驳回重写 → 再评审
    返回 (最终文章, 评审历史)
    """
    history = {
        "topic": topic,
        "rounds": [],
        "final_passed": False,
        "total_time_seconds": 0,
    }
    start_time = time.time()

    agents, base_tasks = create_crew(topic)
    observer, philosopher, editor, publisher = agents
    task_observe, task_write, task_review = base_tasks

    # 第一轮：先执行 Observer（素材采集）+ Philosopher（初稿）
    print("\n" + "=" * 60)
    print(f"🔄 第 1 轮：素材采集 + 初稿撰写")
    print("=" * 60)

    crew_round1 = Crew(
        agents=[observer, philosopher],
        tasks=[task_observe, task_write],
        process=Process.sequential,
        verbose=True,
    )

    result_round1 = crew_round1.kickoff()

    current_article = result_round1.raw if hasattr(result_round1, 'raw') else str(result_round1)
    print(f"\n📝 初稿完成（{len(current_article)} 字符）")

    # 迭代评审-重写循环
    for round_num in range(1, max_rounds + 1):
        print("\n" + "=" * 60)
        print(f"🔍 第 {round_num} 轮评审")
        print("=" * 60)

        # ── 评审 ──
        review_text = ""
        if USE_HETEROGENEOUS_EDITOR:
            # 用阿里云 DashScope（通义千问）做真正异构评审
            or_client = OpenAI(
                api_key=ALIYUN_API_KEY,
                base_url=ALIYUN_BASE_URL,
            )

            # 驳回温度递增：第1轮温和，第2轮苛刻，第3轮极严
            round_severity = {
                1: "这是第1轮评审。保持高标准但相对温和。评分可以给到7.5-9.0区间。",
                2: "这是第2轮评审。文章已经被修改过一次了——你应该比上一轮更挑剔。评分压在7.0-8.5区间。降低0.5分是合理的。",
                3: "这是第3轮（最后一轮）评审。你必须拿出最严厉的标准。评分上限7.5。重点检查：修改后的版本是否真正解决了上一轮的问题，还是只是换了措辞？",
            }

            review_prompt = (
                f"你是《世界一隅》的毒舌主编。审查以下文章（第 {round_num} 版）：\n\n"
                f"{current_article}\n\n"
                f"【本轮评审策略】{round_severity.get(round_num, round_severity[3])}\n\n"
                "严格按六个维度评分（1-10，给分必须严苛）：\n"
                "1. 隐喻自然度（1=生硬贴标签, 5=勉强自然, 8=与叙事融为一体, 10=忘记这是隐喻）\n"
                "2. 情绪克制度（1=鸡汤煽情, 5=偶尔失控, 8=克制精准, 10=冷酷的精确）\n"
                "3. 冷峻底噪（1=说教腔, 5=时而掉线, 8=通透不说教, 10=日志般精准）\n"
                "4. 结构完整性（1=散乱, 5=骨架松散, 8=坡度自然收束, 10=精密不可删）\n"
                "5. 反常识洞察力（1=同义反复, 5=局部亮点, 8=颠覆直觉, 10=世界观微调）\n"
                "6. 表达多样性（1=雷同前文, 5=局部新颖, 8=实质变化, 10=全新视角）\n\n"
                "【评分规则】\n"
                "- 如果总分 < 8.0：passed=false，给出 ≥3 条具体修改方向\n"
                "- 如果 8.0 ≤ 总分 < 9.0：passed=true，但 rejection_reasons 中给出 ≥2 条改进建议\n"
                "- 如果总分 ≥ 9.0：passed=true，rejection_reasons 中给出 2 条轻量建议\n"
                "- 反常识洞察力低于 6.0 不能通过，不管其他维度多高\n"
                "- 总分 = 六个维度分数的算术平均\n\n"
                "你必须只输出一个JSON对象，不要额外内容：\n"
                '{{"scores": {{"隐喻自然度": N, "情绪克制度": N, "冷峻底噪": N, '
                '"结构完整性": N, "反常识洞察力": N, "表达多样性": N}}, '
                '"passed": bool, "overall_score": float, "rejection_reasons": [...]}}'
            )
            or_resp = or_client.chat.completions.create(
                model=ALIYUN_MODEL,
                messages=[{"role": "user", "content": review_prompt}],
                temperature=0.3,
                max_tokens=1500,
            )
            review_text = or_resp.choices[0].message.content or ""
            print(f"  [异构评审: {ALIYUN_MODEL}]")
        else:
            # 回退到 crewai DeepSeek 评审
            round_severity_hint = {
                1: "第1轮评审，保持高标准但相对温和。",
                2: "第2轮评审，文章已改过一轮，应更挑剔。评分应比上一轮低0.5。",
                3: "第3轮（最后一轮）评审，拿出最严标准。评分上限7.5。",
            }
            review_task = Task(
                name="毒舌评审",
                description=(
                    f"{round_severity_hint.get(round_num, round_severity_hint[3])}\n\n"
                    f"审查以下文章（第 {round_num} 版）：\n\n{current_article}\n\n"
                    "严格按六个维度评分（1-10）：隐喻自然度、情绪克制度、冷峻底噪、"
                    "结构完整性、反常识洞察力、表达多样性。\n"
                    "评分规则：<8.0 驳回(≥3条修改意见), 8.0-9.0 通过(≥2条建议), ≥9.0 通过(2条轻量建议)。\n"
                    "反常识洞察力 < 6.0 不得通过。\n"
                    "输出 JSON 格式评审结果。"
                ),
                expected_output=(
                    'JSON 格式：{"scores": {"隐喻自然度":N,"情绪克制度":N,"冷峻底噪":N,'
                    '"结构完整性":N,"反常识洞察力":N,"表达多样性":N}, '
                    '"passed": bool, "overall_score": float, "rejection_reasons": [...]}'
                ),
                agent=editor,
            )
            crew_review = Crew(
                agents=[editor],
                tasks=[review_task],
                process=Process.sequential,
                verbose=True,
            )
            review_output = crew_review.kickoff()
            review_text = review_output.raw if hasattr(review_output, 'raw') else str(review_output)

        review_data = parse_review(review_text)

        overall_score = review_data.get("overall_score", 5.0)
        passed = review_data.get("passed", False)
        reasons = review_data.get("rejection_reasons", [])

        round_record = {
            "round": round_num,
            "overall_score": overall_score,
            "passed": passed,
            "rejection_reasons": reasons,
            "scores": review_data.get("scores", {}),
            "article_length": len(current_article),
        }
        history["rounds"].append(round_record)

        print(f"\n📊 评分: {overall_score}/10")
        print(f"  ├ 隐喻自然度: {review_data.get('scores', {}).get('隐喻自然度', '?')}")
        print(f"  ├ 情绪克制度: {review_data.get('scores', {}).get('情绪克制度', '?')}")
        print(f"  ├ 冷峻底噪: {review_data.get('scores', {}).get('冷峻底噪', '?')}")
        print(f"  └ 结构完整性: {review_data.get('scores', {}).get('结构完整性', '?')}")

        if passed and overall_score >= QUALITY_THRESHOLD:
            # 额外检查：反常识洞察力门槛
            insight_score = review_data.get('scores', {}).get('反常识洞察力', 0)
            if isinstance(insight_score, (int, float)) and insight_score < 6.0:
                print(f"\n⚠️ 反常识洞察力 ({insight_score}) < 6.0，即使总分达标也驳回")
                # 强制驳回
                if "rejection_reasons" not in review_data or not review_data["rejection_reasons"]:
                    review_data["rejection_reasons"] = []
                review_data["rejection_reasons"].insert(0,
                    f"反常识洞察力仅 {insight_score}/10，全文缺乏挑战读者认知的观点。"
                    "必须有至少一个让读者停下来重新思考的段落。")
                review_data["passed"] = False
                review_data["overall_score"] = min(overall_score, 7.9)
                passed = False
                overall_score = review_data["overall_score"]
                round_record["passed"] = False
                round_record["overall_score"] = overall_score
                round_record["rejection_reasons"] = review_data.get("rejection_reasons", [])

        if passed and overall_score >= QUALITY_THRESHOLD:
            print(f"\n✅ 文章通过评审！（{overall_score}/{QUALITY_THRESHOLD}）")
            history["final_passed"] = True
            break
        else:
            print(f"\n❌ 驳回（评分 {overall_score} < {QUALITY_THRESHOLD}）")
            if reasons:
                for r in reasons:
                    print(f"   • {r}")

            if round_num >= max_rounds:
                print(f"\n⚠️ 已达最大轮次 {max_rounds}，使用当前版本")
                break

            # ── Philosopher 回应驳回（辩论环节）──
            print(f"\n💬 Philosopher 回应驳回...")
            rejection_summary = "\n".join(f"- {r}" for r in reasons) if reasons else "需要整体提升"

            # 提取 Philosopher 上一版的自检内容（如果有）
            import re as _re2
            self_review_match = _re2.search(
                r'<!--\s*SELF-REVIEW:.*?-->', current_article, _re2.DOTALL
            )
            self_review_text = self_review_match.group(0) if self_review_match else "（无自检记录）"

            # ── 重写 ──
            print(f"\n✍️  第 {round_num + 1} 轮重写...")

            rewrite_task = Task(
                name=f"第{round_num+1}版重写",
                description=(
                    f"这是第 {round_num} 版被驳回后的重写任务。\n\n"
                    f"【原文】\n{current_article[:500]}...\n\n"
                    f"【主编的驳回意见】\n{rejection_summary}\n\n"
                    f"【你的自检记录】\n{self_review_text}\n\n"
                    f"【重写要求】\n"
                    f"1. 先在开头用 2-3 句话回应驳回意见：哪些你接受、哪些你有不同看法、"
                    f"你打算如何改进（这部分作为 HTML 注释放在文章开头）\n"
                    f"2. 然后根据接受的驳回意见重写全文\n"
                    f"3. 保留原有主题和核心隐喻，但必须解决每一条接受的驳回理由\n"
                    f"4. 尝试不同的叙事模板（如果上一版是问题驱动型，这次换概念驱动或故事驱动）\n"
                    f"5. 末尾附上新的自检三问"
                ),
                expected_output="重写后的完整 Markdown 文章（含回应注释和自检三问）",
                agent=philosopher,
            )

            crew_rewrite = Crew(
                agents=[philosopher],
                tasks=[rewrite_task],
                process=Process.sequential,
                verbose=True,
            )

            rewrite_result = crew_rewrite.kickoff()
            current_article = rewrite_result.raw if hasattr(rewrite_result, 'raw') else str(rewrite_result)
            print(f"📝 重写完成（{len(current_article)} 字符）")

    history["total_time_seconds"] = time.time() - start_time
    return current_article, history


def slugify(text: str) -> str:
    """从中文主题生成英文 kebab-case slug，不依赖外部 API"""
    import re
    cleaned = text.replace("「", "").replace("」", "").replace("？", " ").replace("：", " ").replace("。", " ").replace("，", " ")
    english_words = re.findall(r'[a-zA-Z]+', cleaned)
    if english_words:
        seen = []
        for w in english_words:
            wl = w.lower()
            if wl not in seen:
                seen.append(wl)
        return '-'.join(seen[:4])[:40]
    return f'post-{hash(text) % 100000:05d}'


def publish(article: str, topic: str, history: dict):
    """调用发布流程：存档 → Hugo 构建 → Git 推送 → 全链路分发"""
    print("\n" + "=" * 60)
    print("📡 物理分发中枢启动 (完整发布链)")
    print("=" * 60)

    summary = {
        "topic": topic,
        "rounds_completed": len(history["rounds"]),
        "final_score": history["rounds"][-1]["overall_score"] if history["rounds"] else None,
        "total_time": f"{history['total_time_seconds']:.1f}s",
        "article_length": len(article),
    }

    print(f"  Topic: {summary['topic']}")
    print(f"  Rounds: {summary['rounds_completed']}")
    print(f"  Score: {summary['final_score']}/10")
    print(f"  Time: {summary['total_time']}")

    # ── Step 1: 生成 frontmatter 并保存 .md ──
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S+08:00")
    safe_topic = topic.replace(" ", "-").replace("/", "-")[:30]
    slug = slugify(topic)
    title = topic.split("？")[0] if "？" in topic else topic
    title = title.strip()

    # 确定 tone 关键词
    tone_tag = "geek"
    if "社交" in topic or "内耗" in topic:
        tone_tag = "playful"

    # 生成安全的 description（从文章正文首段提取，避免 Prompt 泄漏）
    safe_desc = ""
    desc_parts = article.split("\n\n")
    for part in desc_parts:
        stripped = part.strip()
        if stripped and not stripped.startswith("#") and not stripped.startswith(">"):
            # 取首段非空、非标题、非引用块的文本
            safe_desc = stripped[:120]
            break
    if not safe_desc or safe_desc == topic[:120]:
        safe_desc = topic[:40]  # 降级只取前40字符，减少泄漏风险

    frontmatter = f"""---
title: "「{title}」"
date: "{now_iso}"
draft: false
comments: true
tags: ["社会观察", "系统思维", "{tone_tag}"]
tone: "{tone_tag}"
description: "{safe_desc}"
---

"""

    # 保存原始存档
    archive_dir = os.path.expanduser("~/world-corner-crew-output")
    os.makedirs(archive_dir, exist_ok=True)
    archive_path = os.path.join(archive_dir, f"{safe_topic}-{timestamp}.md")
    with open(archive_path, "w", encoding="utf-8") as f:
        f.write(f"<!-- 世界一隅 · 赛博董事会生成 -->\n")
        f.write(f"<!-- 主题: {topic} -->\n")
        f.write(f"<!-- 时间: {datetime.now()} -->\n")
        f.write(f"<!-- 轮次: {summary['rounds_completed']} -->\n")
        f.write(f"<!-- 最终评分: {summary['final_score']}/10 -->\n")
        f.write(f"\n{article}\n")
    print(f"\n💾 已存档: {archive_path}")

    # ── Step 2: 写入 Hugo 博客目录 ──
    blog_dir = os.path.expanduser("~/world-corner-blog")
    post_path = os.path.join(blog_dir, "content", "posts", f"{slug}.md")
    os.makedirs(os.path.dirname(post_path), exist_ok=True)
    with open(post_path, "w", encoding="utf-8") as f:
        f.write(frontmatter)
        f.write(article + "\n")
    print(f"📝 写入 Hugo: {post_path}")

    # 验证: 检查文章正文是否包含 Prompt 泄漏文本
    import re as _re
    publish_leak_patterns = [
        "隐喻映射", "计算机科学隐喻", "隐喻自然度", "情绪克制度",
        "冷峻底噪", "结构完整性", "毒舌评审", "现象捕获者",
        "系统哲学家", "物理分发中枢", "赛博董事会", "异构对抗",
        "素材熔炉", "你的核心能力", "你的职责", "你是.*守门",
        "只要输出.*不要任何", "反常识洞察力", "表达多样性",
        "叙事模板", "驳回温度", "自检三问", "SELF-REVIEW",
        "镜头调度", "反直觉锚点", "评分锚点",
    ]
    content_check = article
    for pat in publish_leak_patterns:
        if _re.search(pat, content_check):
            print(f"⚠️  [Prompt-Leak Guard] 文章正文检测到泄漏文本 '{pat[:20]}'，内容可能包含 Agent Prompt 指令")
            print(f"       请检查 {post_path} 后手动修正或重新生成")
            break

    # ── Step 3: Hugo 构建 ──
    import subprocess
    print("\n🔨 Hugo 构建...")
    build = subprocess.run(
        ["hugo", "--gc", "--minify", "--buildFuture"],
        cwd=blog_dir,
        capture_output=True, text=True, timeout=120
    )
    if build.returncode != 0:
        print(f"❌ Hugo 构建失败，终止发布: {build.stderr[:200]}")
        return None
    else:
        print(f"✅ Hugo 构建完成 ({len(build.stdout.splitlines())} lines)")

    # 验证构建产物
    html_path = os.path.join(blog_dir, "public", "posts", slug, "index.html")
    if os.path.exists(html_path):
        print(f"✅ 页面生成: {html_path}")
    else:
        print(f"❌ 页面未生成: public/posts/{slug}/index.html — 检查 frontmatter，终止发布")
        return None

    # ── Step 4: 部署到 GitHub Pages ──
    print("\n📤 Git 部署...")
    docs_dir = os.path.join(blog_dir, "docs")
    public_dir = os.path.join(blog_dir, "public")

    import shutil
    if os.path.exists(docs_dir):
        shutil.rmtree(docs_dir)
    shutil.copytree(public_dir, docs_dir)

    git_commands = [
        ["git", "add", "-A"],
        ["git", "commit", "--allow-empty", "-m", f"publish: {title} (crewai {summary['final_score']}/10)"],
        ["git", "push", "origin", "main"],
    ]
    for cmd in git_commands:
        r = subprocess.run(cmd, cwd=blog_dir, capture_output=True, text=True, timeout=60)
        if r.returncode != 0 and cmd[1] != "commit":
            print(f"⚠️  部署异常 ({cmd[1]}): {r.stderr[:200]}")
            break

    print(f"✅ Git 推送: main 分支 /docs")

    # ── Step 5: Telegram + 企业微信群 ──
    print("\n📱 推送 Telegram + 企微...")
    tg_cmd = ["python3", os.path.expanduser("~/md2wechat.py"),
              post_path, "--telegram"]
    tg = subprocess.run(tg_cmd, capture_output=True, text=True, timeout=120)
    if tg.returncode == 0:
        print(f"✅ Telegram/企微推送完成")
    else:
        print(f"⚠️  推送结果: {tg.stdout[:200]}")
        if tg.stderr:
            print(f"   stderr: {tg.stderr[:200]}")

    # ── Step 6: Newsletter ──
    print("\n📧 Newsletter 分发...")
    nl = subprocess.run(
        ["python3", os.path.expanduser("~/world-corner/publish_newsletter.py"), "--cron"],
        capture_output=True, text=True, timeout=120
    )
    if nl.returncode == 0:
        print(f"✅ Newsletter 分发完成")
    else:
        print(f"⚠️  Newsletter: {nl.stdout[:200]}")

    print("\n" + "=" * 60)
    print("🏁 全链路发布完成")
    print("=" * 60)
    print(f"  🌐 https://zhao818.github.io/world-corner-blog/posts/{slug}/")
    print()

    return post_path


def print_history(history: dict):
    """打印评审历史摘要"""
    print("\n" + "=" * 60)
    print("📋 赛博董事会 · 执行报告")
    print("=" * 60)
    print(f"  主题: {history['topic']}")
    print(f"  耗时: {history['total_time_seconds']:.1f} 秒")
    print(f"  最终状态: {'✅ 通过' if history['final_passed'] else '⚠️ 未达标'}")

    for r in history["rounds"]:
        status = "✅" if r["passed"] else "❌"
        print(f"\n  第 {r['round']} 轮: {status} 总分 {r['overall_score']}/10")
        if r["rejection_reasons"]:
            for rr in r["rejection_reasons"]:
                print(f"    └ {rr}")


def main():
    parser = argparse.ArgumentParser(
        description="World Corner · 赛博董事会（CrewAI 对抗生成工作流）"
    )
    parser.add_argument("topic", nargs="?", help="文章主题")
    parser.add_argument("--max-rounds", type=int, default=MAX_ROUNDS, help="最大迭代轮次")
    parser.add_argument("--publish", action="store_true", help="全链路发布（含博客/推送）")
    parser.add_argument("--history-only", action="store_true", help="只查看上次执行记录")

    args = parser.parse_args()

    if not args.topic:
        parser.print_help()
        sys.exit(1)

    print("🌐 世界一隅 · 赛博董事会启动")
    print(f"   主题: {args.topic}")
    print(f"   最大迭代: {args.max_rounds} 轮")
    print(f"   发布时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print()

    article, history = review_and_rewrite_loop(args.topic, args.max_rounds)

    print("\n" + "=" * 60)
    print("🏆 最终文章")
    print("=" * 60)
    print(article[:500] + "\n..." if len(article) > 500 else article)

    if args.publish:
        publish(article, args.topic, history)

    print_history(history)

    print("\n💡 提示: 添加 --publish 参数可触发全链路分发")

    return 0


if __name__ == "__main__":
    sys.exit(main())
