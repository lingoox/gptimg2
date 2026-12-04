# -*- coding: utf-8 -*-
"""gptrgtry 转公开前的脱敏器。

⚠️ **公开前必须跑这个** —— gptrgtry 的历史里留过这些真值。

⚠️ **真值表不在这个文件里** —— 它写在 `tools/secret_map.local.json`
（已 gitignore）。理由很直接：替换表里写的就是要删掉的真值，
把它硬编码进工具等于把真值抄了一份进仓库。

替换表的每一行长这样：

    {"old": "<真值>", "new": "<占位符>", "why": "<这是什么>"}

用法：
    python tools/redact.py files  <路径>...   # 改工作树里的文件
    python tools/redact.py check  <路径>...   # 只报告命中
    python tools/redact.py filter             # 打印 filter-branch 的 index-filter 片段
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import secretmap  # noqa: E402


def replacements():
    """返回 [(old, new, why), ...] —— 从本地（gitignore 的）替换表读。"""
    return secretmap.load()


# ⚠️ **提交元数据里的邮箱**（每个 commit 的 author）不在替换表里 ——
#    那要重写全部提交，代价大；作者邮箱公开在开源项目里很常见。


def redact_text(text):
    """返回 (新文本, 命中列表)。"""
    hits = []
    for old, new, why in replacements():
        n = text.count(old)
        if n:
            hits.append((old, new, why, n))
            text = text.replace(old, new)
    return text, hits


def cmd_files(paths):
    total = 0
    for path in paths:
        if not os.path.isfile(path):
            print("跳过（不存在）：%s" % path)
            continue
        raw = open(path, "rb").read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            print("跳过（非 utf-8）：%s" % path)
            continue
        new_text, hits = redact_text(text)
        if not hits:
            continue
        # 保持原来的换行风格
        newline = "\r\n" if b"\r\n" in raw else "\n"
        if newline == "\r\n":
            new_text = new_text.replace("\r\n", "\n").replace("\n", "\r\n")
        with open(path, "wb") as fh:
            fh.write(new_text.encode("utf-8"))
        for old, new, why, n in hits:
            print("  %-42s x%-3d -> %-42s (%s)" % (old, n, new, why))
            total += n
    print("--- 共替换 %d 处 ---" % total)
    return 0


def cmd_check(paths):
    total = 0
    table = replacements()
    if not table:
        secretmap.note()
        return 1
    for path in paths:
        if not os.path.isfile(path):
            continue
        text = open(path, encoding="utf-8", errors="replace").read()
        for old, new, why in table:
            n = text.count(old)
            if n:
                print("  %-42s x%-3d  %s" % (old, n, why))
                total += n
    print("--- 命中 %d 处 ---" % total)
    return 0 if total == 0 else 1


def cmd_filter():
    """打印可直接喂给 git filter-branch --index-filter 的片段。"""
    pairs = "\n".join(
        '  printf "%%s\\n" "$c" | sed -e "s/%s/%s/g" | git hash-object -w --stdin'
        % (re.escape(old).replace("/", r"\/"), new)
        for old, new, _ in replacements()
    )
    print(
        """git filter-branch --index-filter '
git ls-files -s | while read -r mode sha stage path; do
  case "$path" in
    docs/capture/*|docs/orchestration/reports/P3-13-task1-review.md|docs/orchestration/tasks/X-11.md|docs/orchestration/tasks/X-12.md)
      new=$(git cat-file blob "$sha" | \\
%s)
      if [ "$new" != "$sha" ]; then
        git update-index --cacheinfo "$mode" "$new" "$path"
      fi
      ;;
  esac
done
' -- --all"""
        % pairs
    )
    return 0


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "files":
        return cmd_files(argv[2:])
    if cmd == "check":
        return cmd_check(argv[2:])
    if cmd == "filter":
        return cmd_filter()
    print("未知命令：%s" % cmd)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
