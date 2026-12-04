# -*- coding: utf-8 -*-
"""扫描 gptrgtry **已跟踪**的文件里的真实凭据（推送 GitHub 前的安全闸）。

⚠️ 只扫 `git ls-files` 列出来的文件 —— 未跟踪的本地文件本来就不会推。
"""
import os
import re
import subprocess
import sys

REPO = r"D:\lingoox_workspace\gptrgtry\.claude\worktrees\feature+p2-imgapi-fingerprint-templates"

PATS = {
    "JWT": r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
    "Bearer值": r"Bearer\s+[A-Za-z0-9._\-]{20,}",
    "cookie值": r"(?i)(?:__Secure-next-auth-session-token|cf_clearance|_dd_s_v2|__cf_bm)\s*=\s*[A-Za-z0-9%\-_.]{10,}",
    "Cookie头": r"(?i)cookie\s*[:=]\s*[\"'][^\"']{20,}[\"']",
    "Authorization值": r"(?i)authorization\s*[:=]\s*[\"'][^\"']{20,}[\"']",
    "代理口令": r"://[^/\s:@\"']+:[^/\s@\"']{4,}@",
    "sk-密钥": r"\bsk-[A-Za-z0-9]{16,}",
    "邮箱": r"[A-Za-z0-9._%+\-]+@(?!example\.|noreply@anthropic|github\.com)[A-Za-z0-9.\-]+\.[A-Za-z]{2,}",
    "私钥": r"BEGIN [A-Z ]*PRIVATE KEY",
    "长十六进制": r"\b[0-9a-fA-F]{40,}\b",
    "数据库口令": r"(?i)(db_?password|db_?pass|admin_?token|proxy_?token|api_?key)\s*[:=]\s*[\"'][^\"']{6,}[\"']",
}

files = subprocess.run(
    ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
).stdout.splitlines()

hits = 0
for rel in files:
    path = os.path.join(REPO, rel.replace("/", os.sep))
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        continue
    for label, pattern in PATS.items():
        for m in re.finditer(pattern, text):
            line = text[: m.start()].count("\n") + 1
            snippet = m.group(0)[:70].replace("\n", " ")
            print("[%s] %s:%d  ->  %s" % (label, rel, line, snippet))
            hits += 1

print("--- 扫描完成：%d 个已跟踪文件，%d 处命中 ---" % (len(files), hits))
sys.exit(0)
