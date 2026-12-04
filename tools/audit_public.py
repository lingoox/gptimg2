# -*- coding: utf-8 -*-
"""gptrgtry 转公开前的深度审计：找「真能用的」敏感物。

比 credscan 更严：只认「形状上像真凭据」的命中，不认占位符。
"""
import os
import re
import subprocess
import sys
from collections import Counter

REPO = r"D:\lingoox_workspace\gptrgtry\.claude\worktrees\feature+p2-imgapi-fingerprint-templates"

# 占位符白名单：命中里含这些词的直接判为「测试数据」
PLACEHOLDER = re.compile(
    r"example|placeholder|xxxxx|not-a-real|dummy|fake|test-|test_|测试|占位|示例|假|sample|redact|已隐藏|hidden|\*\*\*",
    re.I,
)

CHECKS = {
    # 真的 JWT（三段、base64、payload 非 test）
    "JWT(真)": r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}",
    # access_token / refresh_token 的赋值
    "token赋值": r"(?i)(access_token|refresh_token|id_token|bearer_token|api_key|apikey|password|passwd|totp_secret|totp)\s*[:=]\s*[\"'][^\"'\s]{12,}[\"']",
    # Cookie 头里的会话 cookie
    "会话cookie值": r"(?i)(__Secure-next-auth-session-token|__Secure-next-auth\.session-token|cf_clearance|_dd_s_v2|__cf_bm)\s*[=:]\s*[\"']?[A-Za-z0-9%\-_.]{20,}",
    # device_id / account_id / conversation_id 的 UUID 实值
    "UUID实值": r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    # 非回环的 IPv4
    "公网IP": r"\b(?!(?:127|0|10|192\.168|172\.(?:1[6-9]|2\d|3[01])|255)\.)(?:\d{1,3}\.){3}\d{1,3}\b",
    # 私钥
    "私钥": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
}

files = subprocess.run(
    ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
).stdout.splitlines()

total = 0
summary = Counter()
samples = {}

for rel in files:
    path = os.path.join(REPO, rel.replace("/", os.sep))
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        continue
    for label, pattern in CHECKS.items():
        for m in re.finditer(pattern, text):
            snippet = m.group(0)
            if PLACEHOLDER.search(snippet):
                continue
            # UUID / IP 常见于示例、图示、文档举例 —— 但仍列出来人工判
            line = text[: m.start()].count("\n") + 1
            summary[label] += 1
            total += 1
            samples.setdefault(label, []).append("%s:%d -> %s" % (rel, line, snippet[:60]))

print("=" * 70)
print("gptrgtry 公开前深度审计（%d 个已跟踪文件）" % len(files))
print("=" * 70)
for label in CHECKS:
    n = summary.get(label, 0)
    print("\n【%s】%d 处" % (label, n))
    for s in samples.get(label, [])[:12]:
        print("   ", s)
    if n > 12:
        print("    ... 还有 %d 处" % (n - 12))

print("\n" + "=" * 70)
print("合计 %d 处需人工判读（占位符已自动排除）" % total)
