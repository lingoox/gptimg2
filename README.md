# gptimg2

> **ChatGPT 生图（`gpt-image-2`）的多账号池网关** —— 对外 OpenAI 兼容 API，对内一池账号自动续航。

## ⚠️ 现在是什么状态

**设计已定稿，代码一行没写。** 本仓库当前的全部资产是**文档**。

👉 **换机 / 新会话 / 接手，先读 [`docs/HANDOVER.md`](docs/HANDOVER.md)** —— 里面有全貌、已定的决定、未决问题、上游接口清单、凭据纪律、换机后的操作步骤。

## 文档

| 文件 | 管什么 |
|---|---|
| [`docs/HANDOVER.md`](docs/HANDOVER.md) | ⭐ **交接与现状** —— 先读这个 |
| [`docs/superpowers/specs/2026-12-03-gptimg2-v1-design.md`](docs/superpowers/specs/2026-12-03-gptimg2-v1-design.md) | **整体规格**：目标 / 范围 / 对外契约 / 时序 / 配置 / 错误码表 / 风险表 |
| [`docs/superpowers/specs/2026-12-04-gptimg2-core-libs-design.md`](docs/superpowers/specs/2026-12-04-gptimg2-core-libs-design.md) | ⭐ **我们加的九个库的落地形态** —— 包名 / 函数签名 / 依赖图谱 / 使用示例（**实现的唯一依据**） |
| `docs/superpowers/plans/2026-12-04-gptimg2-v1-implementation.md` | ⚠️ **已作废**（设计定稿前抢跑的）—— 只当历史；里面的「代码事实」仍有效 |

## 另一份代码

代码要**从 gptrgtry 移植** ⇒ 另需 clone：

```bash
git clone git@github.com:lingoox/gptrgtry.git
cd gptrgtry && git checkout worktree-feature+p2-imgapi-fingerprint-templates
```

⚠️ **必须 checkout 那个 worktree 分支**，不是 `master` —— 我们要搬的 `internal/imgapi` / `internal/browserfp` / `cmd/gateway` 都在那个分支上。

## 凭据纪律（红线）

真实凭据**只从命令行、环境变量、邮箱清单来**；
**代码 / 测试 / 文档 / 提交里不出现**真实邮箱、密码、token、cookie。
提交前跑：`python tools/credscan.py`（应 0 命中）。
