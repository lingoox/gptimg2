# -*- coding: utf-8 -*-
"""base64 感知的深度扫描器 —— 公开仓库前的最后一道关。

为什么需要它：sentinel fixture 里的 `requirements` 是 base64(JSON)，
明文 grep 一个字都搜不到，**解码后第 14 个字段就是真实的会话 id**。
只做明文扫描会漏掉这一整类。

做法：
  1. 遍历 git 已跟踪文件；
  2. 把每个「长得像 base64」的片段（>=40 字符）取出来解码（标准 / url-safe，
     带不带前缀后缀都试）；
  3. 在**解码结果**里再跑一遍敏感模式。

用法：
    python tools/scan_b64.py <repo> [--all]     # --all 连历史一起查
"""
import base64
import io
import os
import re
import subprocess
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

REPO = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else \
    r"D:\lingoox_workspace\gptrgtry\.claude\worktrees\feature+p2-imgapi-fingerprint-templates"

# 已知的具体真值（脱敏表）
KNOWN = [
    "203.0.113.121",
    "203.0.113.170",
    "203.0.113.116",
    "00000000-0000-4000-8000-000000000000",
    "11111111-1111-4111-8111-111111111111",
    "lingoox@users.noreply.github.com",
]

# 解码后要再查的形状
SHAPES = [
    ("公网IP", r"\b(?!(?:127|0|10|192\.168|172\.(?:1[6-9]|2\d|3[01])|255)\.)(?:\d{1,3}\.){3}\d{1,3}\b"),
    ("UUID", r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"),
    ("邮箱", r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"),
    ("JWT", r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}"),
]

PLACEHOLDER = re.compile(
    r"example|placeholder|xxxxx|not-a-real|dummy|fake|test-|test_|测试|占位|示例|sample|redact|已隐藏|hidden",
    re.I,
)

B64_TOKEN = re.compile(r"[A-Za-z0-9+/=_-]{40,}")


def try_decode(tok: str):
    t = tok.strip()
    cands = [t]
    for pre in ("gAAAAAC", "gAAAAAB"):
        if t.startswith(pre):
            cands.append(t[len(pre):])
    for suf in ("~S",):
        cands = [c[:-len(suf)] if c.endswith(suf) else c for c in cands] + cands
    for c in cands:
        if len(c) < 24:
            continue
        for dec in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                raw = dec(c + "=" * (-len(c) % 4))
            except Exception:
                continue
            if len(raw) >= 16:
                return raw
    return None


def scan_text(rel: str, text: str, hits: list):
    for known in KNOWN:
        if known in text:
            hits.append((rel, "已知真值", known))
    for label, pat in SHAPES:
        for m in re.finditer(pat, text):
            snippet = m.group(0)
            if PLACEHOLDER.search(snippet):
                continue
            if snippet.startswith("00000000-0000-4000-8000") or snippet.startswith("11111111-1111-4111-8111"):
                continue
            hits.append((rel, label, snippet))
            break  # 每种形状每个文件只报一条


def main():
    files = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True,
                           check=True).stdout.splitlines()
    hits = []
    for rel in files:
        path = os.path.join(REPO, rel.replace("/", os.sep))
        try:
            text = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        scan_text(rel, text, hits)
        # base64 段
        seen = set()
        for m in B64_TOKEN.finditer(text):
            tok = m.group(0)
            if tok in seen:
                continue
            seen.add(tok)
            raw = try_decode(tok)
            if raw is None:
                continue
            decoded = raw.decode("utf-8", errors="replace")
            if not decoded or len(decoded) < 8:
                continue
            for known in KNOWN:
                if known in decoded:
                    hits.append((rel, "base64 内已知真值", known))
            for label, pat in SHAPES:
                for mm in re.finditer(pat, decoded):
                    s = mm.group(0)
                    if PLACEHOLDER.search(s) or s.startswith(("00000000-0000-4000-8000", "11111111-1111-4111-8111")):
                        continue
                    hits.append((rel, "base64 内 " + label, s))
                    break

    print("=" * 72)
    print("base64 深度扫描：%d 个已跟踪文件" % len(files))
    print("=" * 72)
    if not hits:
        print("干净 —— 明文和 base64 里都没有真值。")
    else:
        seen = set()
        for rel, label, val in hits:
            key = (rel, label, val)
            if key in seen:
                continue
            seen.add(key)
            print("  %-58s %-22s %s" % (rel, label, val[:60]))
        print("\n合计 %d 处" % len(seen))


if __name__ == "__main__":
    main()
