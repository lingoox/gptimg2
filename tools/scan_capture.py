# -*- coding: utf-8 -*-
"""扫 docs/capture/ 里的真实账号痕迹（邮箱 / account-id / token / 动态域名）。"""
import os
import re

BASE = r"D:\lingoox_workspace\gptrgtry\.claude\worktrees\feature+p2-imgapi-fingerprint-templates\docs\capture"

PATS = {
    "邮箱": r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}",
    "account-id值": r"(?i)chatgpt-account-id\s*[:=]\s*[\"']?([A-Za-z0-9\-]{8,})",
    "token值": r"(?i)(?:access_token|refresh_token|session-token|set-cookie)\s*[:=]\s*[\"']?([A-Za-z0-9._\-]{16,})",
    "动态域名": r"\b[a-z0-9\-]+\.(?:duckdns\.org|no-ip\.org|ngrok\.io|trycloudflare\.com)\b",
    "设备/账号指纹": r"\b[0-9a-f]{32}\b",
}

hits = 0
for root, _dirs, files in os.walk(BASE):
    for name in files:
        path = os.path.join(root, name)
        rel = os.path.relpath(path, BASE).replace(os.sep, "/")
        text = open(path, encoding="utf-8", errors="replace").read()
        for label, pattern in PATS.items():
            for m in re.finditer(pattern, text):
                line = text[: m.start()].count("\n") + 1
                print("  [%s] %s:%d -> %s" % (label, rel, line, m.group(0)[:80]))
                hits += 1

print("--- capture 目录命中 %d 处 ---" % hits)
