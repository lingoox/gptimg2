# -*- coding: utf-8 -*-
"""检查 sentinel fixture 里每个 base64 字段解出来后藏着什么。

用法：python tools/inspect_fixture.py <fixture.json>

⚠️ 要查的真值从 `tools/secret_map.local.json` 读（已 gitignore）——
   本文件里不写真值。
"""
import base64
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import secretmap  # noqa: E402

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

SENSITIVE = {old: why for old, _new, why in secretmap.load()}


def b64_any(s):
    """尽量把一个字符串当 base64 解开；解不了返回 None。"""
    t = s.strip()
    t = t[len("gAAAAAC"):] if t.startswith("gAAAAAC") else t
    t = t[:-2] if t.endswith("~S") else t
    t += "=" * (-len(t) % 4)
    try:
        return base64.b64decode(t)
    except Exception:
        return None


def show(path):
    d = json.load(open(path, encoding="utf-8"))
    print("字段：", list(d.keys()))
    for k, v in d.items():
        if not isinstance(v, str):
            continue
        raw = b64_any(v)
        if raw is None:
            print("\n[%s] 非 base64 文本：%s" % (k, v[:80]))
            continue
        text = raw.decode("utf-8", errors="replace")
        print("\n[%s] 解码后 %d 字节" % (k, len(raw)))
        hits = []
        for needle, why in SENSITIVE.items():
            if needle in v or needle in text:
                hits.append(why)
        print("    敏感命中：%s" % (", ".join(hits) if hits else "无"))
        if text.startswith("[") or text.startswith("{"):
            try:
                obj = json.loads(text)
                if isinstance(obj, list):
                    for i, item in enumerate(obj):
                        s = json.dumps(item, ensure_ascii=False)
                        print("      [%2d] %s" % (i, s[:100]))
                else:
                    print("      " + json.dumps(obj, ensure_ascii=False)[:600])
            except Exception:
                print("      " + text[:400])
        else:
            print("      " + text[:400])


if __name__ == "__main__":
    for p in sys.argv[1:]:
        print("=" * 70)
        print(p)
        print("=" * 70)
        show(p)
