#!/usr/bin/env python3
"""
scrape_subscribers.py
=====================
从 Giscus/GitHub Discussions 评论中提取订阅暗号，自动录入 subscribers.json。

工作流程：
1. 使用 GitHub GraphQL API 获取仓库所有 Discussion 的评论
2. 逐条匹配 "订阅："+"邮箱" 暗号
3. 去重：跳过 sent_history.log 中已发送过的邮箱
4. 自动调用 publish_newsletter.py --add-sub 添加新订阅者
5. 可选：发送欢迎邮件
"""

import os
import sys
import re
import json
import argparse
import subprocess
from datetime import datetime, timezone, timedelta
from pathlib import Path
import urllib.request
import urllib.error
import socks
import socket

# ============================================================
# 配置
# ============================================================

REPO_OWNER = "zhao818"
REPO_NAME = "world-corner-blog"
CFG_DIR = Path.home() / ".config" / "world-corner"
SUBSCRIBERS_FILE = CFG_DIR / "subscribers.json"
SENT_HISTORY_LOG = CFG_DIR / "sent_history.log"
PROXY = "http://192.168.10.85:7897"

TZ_CST = timezone(timedelta(hours=8))

CONFIG = {
    "proxy_host": "192.168.10.85",
    "proxy_port": 7897,
}

# ============================================================
# GitHub API
# ============================================================

def get_github_token() -> str:
    """从 ~/.config/world-corner/.github_token 读取 Token"""
    token_path = CFG_DIR / ".github_token"
    if token_path.exists():
        return token_path.read_text(encoding="utf-8").strip()
    return None


def fetch_discussions(token: str, proxy: str = None) -> list:
    """
    使用 GitHub GraphQL API 获取所有 Discussion。
    返回 [{title, body, comments: [{author, body, createdAt}]}]
    """
    import urllib.request
    import urllib.error

    query = """
    query($owner: String!, $repo: String!, $cursor: String) {
      repository(owner: $owner, name: $repo) {
        discussions(first: 100, after: $cursor) {
          pageInfo { hasNextPage endCursor }
          nodes {
            title
            body
            comments(first: 50) {
              nodes {
                author { login }
                body
                createdAt
              }
            }
          }
        }
      }
    }
    """

    # 局部 SOCKS5 代理 — 仅本函数内生效，退出时恢复
    orig_socket = socket.socket
    socks.set_default_proxy(
        socks.SOCKS5, CONFIG["proxy_host"], CONFIG["proxy_port"],
    )
    socket.socket = socks.socksocket

    discussions = []
    cursor = None
    has_next = True

    try:
        while has_next:
            variables = {"owner": REPO_OWNER, "repo": REPO_NAME, "cursor": cursor}
            payload = json.dumps({"query": query, "variables": variables}).encode()

            req = urllib.request.Request(
                "https://api.github.com/graphql",
                data=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )

            try:
                resp = urllib.request.urlopen(req, timeout=30)
                data = json.loads(resp.read().decode())
            except Exception as e:
                print(f"  ❌ API 请求失败: {e}")
                break

            if "errors" in data:
                print(f"  ❌ GraphQL 错误: {data['errors']}")
                break

            repo_data = data.get("data", {}).get("repository", {})
            disc_data = repo_data.get("discussions", {})
            nodes = disc_data.get("nodes", [])
            discussions.extend(nodes)

            page_info = disc_data.get("pageInfo", {})
            has_next = page_info.get("hasNextPage", False) and len(nodes) > 0
            cursor = page_info.get("endCursor")
    finally:
        socket.socket = orig_socket

    return discussions


# ============================================================
# 邮箱提取
# ============================================================

EMAIL_PATTERN = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
SUBSCRIBE_PATTERN = re.compile(
    r"订阅\s*[：:]\s*([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})"
)


def extract_subscriptions(text: str) -> set:
    """
    从文本中提取符合 "订阅：邮箱" 格式的邮箱。
    返回 set of emails。
    """
    emails = set()
    # 优先匹配 "订阅：邮箱" 格式
    for m in SUBSCRIBE_PATTERN.finditer(text):
        emails.add(m.group(1).strip().lower())
    # 如果没有 "订阅：" 标记，则回退提取所有邮箱（需要手动确认）
    return emails


def extract_all_emails(text: str) -> set:
    """提取文本中所有邮箱地址"""
    return set(m.group(0).lower() for m in EMAIL_PATTERN.finditer(text))


# ============================================================
# 去重 & 添加
# ============================================================

def load_sent_history() -> set:
    """加载已发记录中的邮箱"""
    if not SENT_HISTORY_LOG.exists():
        return set()
    emails = set()
    for line in SENT_HISTORY_LOG.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = re.findall(r"\[([^\]]+)\]", line)
        if len(parts) >= 3:
            emails.add(parts[2])
    return emails


def add_subscribers(emails: set, sent_emails: set) -> list:
    """
    添加新订阅者（去重 + 检查是否已在列表中）。
    返回新添加的邮箱列表。
    """
    # 加载现有订阅者
    if SUBSCRIBERS_FILE.exists():
        subs = json.loads(SUBSCRIBERS_FILE.read_text(encoding="utf-8"))
    else:
        subs = []

    existing_emails = set(s["email"] for s in subs)
    new_added = []

    for email in sorted(emails):
        if email in existing_emails:
            print(f"  ⏭ {email} 已在订阅列表中")
            continue
        if email in sent_emails:
            print(f"  ⏭ {email} 已在发送记录中（曾收过邮件）")
            continue

        # 用邮箱前缀作为默认名
        name = email.split("@")[0]
        subs.append({"name": name, "email": email})
        new_added.append(email)
        print(f"  ✅ 已添加: {name} <{email}>")

    if new_added:
        SUBSCRIBERS_FILE.write_text(
            json.dumps(subs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\n📊 本次新增 {len(new_added)} 个订阅者")

    return new_added


# ============================================================
# CLI
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="从 Giscus/GitHub Discussions 提取订阅邮箱"
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="只扫描不添加，打印发现的新邮箱")
    parser.add_argument("--text", type=str,
                        help="手动输入文本（替代 API 拉取），测试时用")
    parser.add_argument("--token", type=str,
                        help="GitHub Personal Access Token（默认从环境变量读取）")
    args = parser.parse_args()

    if args.text:
        # 测试模式：从传入文本提取
        emails = extract_subscriptions(args.text)
        # 如果没有 "订阅：" 标记，回退提取所有邮箱
        if not emails:
            all_emails = extract_all_emails(args.text)
            if all_emails:
                print(f"📧 未发现 '订阅：' 暗号，但发现以下邮箱:")
                for e in sorted(all_emails):
                    print(f"  - {e}")
                print("\n⚠ 如需自动添加，请使用 '订阅：邮箱' 格式回复")
            else:
                print("📭 未发现任何邮箱")
            return
    else:
        # API 模式
        token = args.token or get_github_token()
        if not token:
            print("❌ 未找到 GitHub Token。请设置 GITHUB_TOKEN 环境变量或 --token")
            print("   生成地址: https://github.com/settings/tokens (需要 discussions:read 权限)")
            sys.exit(1)

        print(f"📡 拉取 Discussions...")
        discussions = fetch_discussions(token, PROXY)
        print(f"   共 {len(discussions)} 个 Discussion")

        emails = set()
        for disc in discussions:
            title = disc.get("title", "")
            body = disc.get("body", "")
            emails |= extract_subscriptions(title + "\n" + body)
            for comment in disc.get("comments", {}).get("nodes", []):
                comment_body = comment.get("body", "")
                emails |= extract_subscriptions(comment_body)

    print(f"\n📧 发现 {len(emails)} 个订阅暗号")
    for e in sorted(emails):
        print(f"  - {e}")

    if not emails:
        return

    if args.dry_run:
        print("\n⏸ dry-run 模式，未进行任何添加")
        return

    # 去重
    sent_emails = load_sent_history()
    print(f"\n📜 已发送记录中 {len(sent_emails)} 个邮箱")

    new_added = add_subscribers(emails, sent_emails)

    if new_added:
        print(f"\n✅ 共新增 {len(new_added)} 个订阅者")
        print("   下次 cron 运行时将自动覆盖全体订阅者")
    else:
        print("\n📭 无新增订阅者")


if __name__ == "__main__":
    main()
