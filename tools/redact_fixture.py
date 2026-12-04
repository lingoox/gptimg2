# -*- coding: utf-8 -*-
"""sentinel fixture 脱敏器（gptrgtry 转公开用）。

问题：fixture 里的 `requirements` token 是 base64(JSON 数组)，第 14 个字段就是
真实的 OpenAI SDK 会话 id（`this.sid`）。明文 grep 搜不到，**但公开后任何人
base64 解一下就能读到**。

解法：
  1. 解开 requirements → JSON 数组 → 把 [14] 换成占位 UUID → 重新 base64 编码；
  2. ⚠️ **三段 dx 必须用新的 requirements 重新加密** ——
     上游的编码是 `dx = latin1Base64(明文 XOR requirements)`（循环 XOR）。
     只换 requirements 而不重算 dx，抓包字节码就解不开 ⇒ 回归测试全挂。
     做法：oldPlain = decode(oldDx) XOR oldReq；newDx = encode(oldPlain XOR newReq)。
  3. `device_id` 是明文真值，换成占位 UUID。

用法：
    python tools/redact_fixture.py <fixture.json> [--check]
"""
import base64
import io
import json
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

SID_PLACEHOLDER = "00000000-0000-4000-8000-000000000000"
DEVICE_PLACEHOLDER = "11111111-1111-4111-8111-111111111111"

DX_FIELDS = ("collector_dx", "snapshot_dx", "turnstile_dx")


def xor_bytes(data: bytes, key: bytes) -> bytes:
    if not key:
        return data
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def split_token(token: str):
    """把 'gAAAAAC<base64>~S' 拆成 (前缀, base64 体, 后缀)。"""
    prefix = ""
    suffix = ""
    if token.startswith("gAAAAAC"):
        prefix, token = "gAAAAAC", token[len("gAAAAAC"):]
    if token.endswith("~S"):
        token, suffix = token[:-2], "~S"
    return prefix, token, suffix


def decode_req_body(token: str) -> bytes:
    _prefix, body, _suffix = split_token(token.strip())
    return base64.b64decode(body + "=" * (-len(body) % 4))


def encode_req_token(body: bytes, prefix: str, suffix: str) -> str:
    return prefix + base64.b64encode(body).decode("ascii") + suffix


def redact(path: str, check_only: bool = False) -> int:
    raw = open(path, "rb").read()
    newline = "\r\n" if b"\r\n" in raw else "\n"
    text = raw.decode("utf-8")
    data = json.loads(text)

    old_req = data["requirements"]
    prefix, body_b64, suffix = split_token(old_req.strip())
    fields = json.loads(decode_req_body(old_req).decode("utf-8"))

    if len(fields) < 18:
        raise SystemExit("requirements 字段数异常：%d" % len(fields))

    old_sid = fields[14]
    if old_sid == SID_PLACEHOLDER:
        print("requirements[14] 已经是占位符，跳过 requirements 重写")
        new_req = old_req
    else:
        fields[14] = SID_PLACEHOLDER
        new_body = json.dumps(fields, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        new_req = encode_req_token(new_body, prefix, suffix)
        print("requirements[14]: %s -> %s" % (old_sid, SID_PLACEHOLDER))

    old_key = old_req.strip().encode("latin-1")
    new_key = new_req.strip().encode("latin-1")

    changed = {}
    for name in DX_FIELDS:
        if name not in data:
            continue
        old_dx = data[name]
        decoded = base64.b64decode(old_dx + "=" * (-len(old_dx) % 4))
        plain = xor_bytes(decoded, old_key)
        new_dx = base64.b64encode(xor_bytes(plain, new_key)).decode("ascii")
        # 自检：新旧明文必须完全一致
        check = xor_bytes(base64.b64decode(new_dx + "=" * (-len(new_dx) % 4)), new_key)
        if check != plain:
            raise SystemExit("%s 重加密自检失败" % name)
        changed[name] = (old_dx, new_dx)
        print("%s: 用新 requirements 重新加密（明文一致，自检通过）" % name)

    changed["requirements"] = (old_req, new_req)
    if data.get("device_id") and data["device_id"] != DEVICE_PLACEHOLDER:
        changed["device_id"] = (data["device_id"], DEVICE_PLACEHOLDER)
        print("device_id: %s -> %s" % (data["device_id"], DEVICE_PLACEHOLDER))

    if check_only:
        print("--- 只检查，未写入 ---")
        return 0

    for name, (old, new) in changed.items():
        if old == new:
            continue
        # 在原文里做定点替换，避免整份 JSON 重新序列化导致格式漂移
        needle = json.dumps(old, ensure_ascii=False)
        repl = json.dumps(new, ensure_ascii=False)
        if needle not in text:
            raise SystemExit("原文里找不到 %s 的旧值，放弃写入" % name)
        text = text.replace(needle, repl)

    if newline == "\r\n":
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    with open(path, "wb") as fh:
        fh.write(text.encode("utf-8"))
    print("--- 已写入 %s ---" % os.path.basename(path))
    return 0


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    check = "--check" in sys.argv
    for p in args:
        redact(p, check_only=check)
