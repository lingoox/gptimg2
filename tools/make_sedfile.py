# -*- coding: utf-8 -*-
"""从本地替换表生成 sed 脚本文件，供 `git filter-branch --index-filter` 使用。

为什么要有这个：filter-branch 的 index-filter 只能拿到一段 shell 命令，
而替换表里的真值不能写死在仓库里 ⇒ 在**运行的时候**从
`tools/secret_map.local.json`（已 gitignore）生成 sed 表达式。

用法：
    python tools/make_sedfile.py <输出文件>
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import secretmap  # noqa: E402

# sed 正则里要转义的字符（用 | 作分隔符，所以 | 也要转义）
SPECIAL = r"\.^$*[]{}()|+?/"


def sed_escape(text: str) -> str:
    out = []
    for ch in text:
        if ch in SPECIAL or ch == "&":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    table = secretmap.load()
    if not table:
        print("没有可用的替换表（%s）—— 生成的 sed 文件将是空的" % secretmap.LOCAL,
              file=sys.stderr)
    lines = ["s|%s|%s|g" % (sed_escape(old), new.replace("&", r"\&"))
             for old, new, _ in table]
    with open(sys.argv[1], "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    print("已生成 %d 条替换 → %s" % (len(lines), sys.argv[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
