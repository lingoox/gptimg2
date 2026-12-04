# -*- coding: utf-8 -*-
"""凭据扫描：确认仓库里没有真实凭据（可安全上传 GitHub）。"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PATS = {
    "JWT": r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
    "Bearer值": r"Bearer\s+[A-Za-z0-9._\-]{20,}",
    "cookie名": r"__Secure-next-auth|cf_clearance|_dd_s_v2|__cf_bm|oai-did",
    "邮箱": r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}",
    "sk-密钥": r"\bsk-[A-Za-z0-9]{16,}",
    "密码赋值": r"(?i)(password|passwd|pwd)\s*[:=]\s*[\"'][^\"']{4,}[\"']",
    "TOTP密钥": r"(?i)(totp_secret|totp)\s*[:=]\s*[\"'][A-Za-z0-9]{16,}[\"']",
    "长十六进制": r"\b[0-9a-fA-F]{32,}\b",
    "私钥": r"BEGIN [A-Z ]*PRIVATE KEY",
    "Cookie头": r"(?i)cookie\s*[:=]\s*[\"'][^\"']{20,}[\"']",
    "Authorization值": r"(?i)authorization\s*[:=]\s*[\"'][^\"']{20,}[\"']",
}

files = []
for dirpath, dirnames, filenames in os.walk(ROOT):
    if ".git" in dirpath.split(os.sep):
        continue
    for name in filenames:
        files.append(os.path.join(dirpath, name))

hits = 0
for path in sorted(files):
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        continue
    rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
    for label, pattern in PATS.items():
        for m in re.finditer(pattern, text):
            line = text[: m.start()].count("\n") + 1
            snippet = m.group(0)[:70].replace("\n", " ")
            print("[%s] %s:%d  ->  %s" % (label, rel, line, snippet))
            hits += 1

print("--- 扫描完成：%d 个文件，%d 处命中 ---" % (len(files), hits))
sys.exit(0)
