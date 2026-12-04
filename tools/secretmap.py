# -*- coding: utf-8 -*-
"""脱敏替换表的加载器。

⚠️ **真值绝不进仓库。** 替换表里写的是「要删掉的真值」，
所以它本身必须只存在于本地、且被 .gitignore 排除。

查找顺序：
  1. 环境变量 `GPTRGTRY_SECRET_MAP` 指向的 JSON 文件；
  2. `tools/secret_map.local.json`（已 gitignore）；
  3. `tools/secret_map.example.json`（只有占位符，等于空操作）。

格式：
    {
      "replacements": [
        {"old": "<真值>", "new": "<占位符>", "why": "<是什么>"}
      ]
    }
"""
import io
import json
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
LOCAL = os.path.join(HERE, "secret_map.local.json")
EXAMPLE = os.path.join(HERE, "secret_map.example.json")
ENV_VAR = "GPTRGTRY_SECRET_MAP"


def load(path=None):
    """返回 [(old, new, why), ...]。找不到就返回空表。"""
    candidates = []
    env = os.environ.get(ENV_VAR)
    if env:
        candidates.append(env)
    if path:
        candidates.append(path)
    candidates.append(LOCAL)
    candidates.append(EXAMPLE)

    for cand in candidates:
        if not cand or not os.path.isfile(cand):
            continue
        try:
            data = json.load(open(cand, encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print("跳过 %s：%s" % (cand, exc), file=sys.stderr)
            continue
        out = []
        for item in data.get("replacements", []):
            old = item.get("old")
            new = item.get("new")
            if not old or not new or old == new:
                continue
            out.append((old, new, item.get("why", "")))
        if out:
            return out
    return []


def note():
    """本地表缺失时提醒一句（避免以为跑的是空表）。"""
    if not os.path.isfile(LOCAL) and not os.environ.get(ENV_VAR):
        print("提示：没有本地替换表（%s），本次扫描/脱敏等于空操作。" % LOCAL,
              file=sys.stderr)


if __name__ == "__main__":
    for old, new, why in load():
        print("  %-42s -> %-42s (%s)" % (old, new, why))
