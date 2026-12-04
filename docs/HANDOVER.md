# gptimg2 —— 交接与现状

> **生成时间**：2026-12-04
> **这份文件是给「换了一台电脑的人」看的** —— clone 下来先读这一份，读完就能接着干，不用重新开脑。

---

## 0. 三十秒版

| | |
|---|---|
| **做什么** | ChatGPT 生图（`gpt-image-2`）的**多账号池网关** —— 对外是 OpenAI 兼容 API，对内是一池账号自动续航（刷新 / 冷却 / 补货 / 限额） |
| **状态** | ⚠️ **设计已定稿，代码一行没写**。本仓库的全部资产 = 2 份设计文档 + 1 份交接文档 + 1 份作废的旧计划 |
| **下一步** | ① 拍板 §8 的未决问题 → ② **重写实现计划**（旧的那份已作废）→ ③ 开始实现 |
| **不做什么** | v1 不做：分布式控制面 · `mask` 局部编辑 · 可观测性指标 · 手机短信 · IPv6 代理服务端 |

---

## 1. 两个仓库，都要 clone

| 仓库 | 是什么 | 地址 | 分支 | 状态（2026-12-04 已核对） |
|---|---|---|---|---|
| **gptimg2** | **本项目**（现在只有文档；将来放代码） | `git@github.com:lingoox/gptimg2.git` | `master` | 本次新建 |
| **gptrgtry** | ⭐ **移植来源** —— 我们要搬的代码在这个仓库里 | `git@github.com:lingoox/gptrgtry.git` | `worktree-feature+p2-imgapi-fingerprint-templates` | ✅ **已在 GitHub 上（2026-12-04 转为 public）**，历史已重写脱敏 ⇒ 换机后 clone 即得全部源码与历史 |

⚠️ **gptrgtry 已于 2026-12-04 转为 public**（脱敏 + 历史重写，见 §13）⇒ 换机后 clone **不需要**登录。

⚠️⚠️ **gptrgtry 一定要 checkout 那个 worktree 分支，不是 `master`**：

```bash
git clone git@github.com:lingoox/gptrgtry.git
cd gptrgtry
git checkout worktree-feature+p2-imgapi-fingerprint-templates
```

- 那个分支上才有 `internal/imgapi`（生图协议）、`internal/browserfp`（指纹模板）、`cmd/gateway` 等我们要搬的东西。
- 原始 worktree 路径（旧机器上）：`.claude/worktrees/feature+p2-imgapi-fingerprint-templates`
- 分支最新 commit（2026-12-04）：`3523b25 docs(orchestration): X-12 实现报告(凭据面收尾…)`
- `master` 最新 commit：`570f575`
- 第三个分支 `worktree-feat-pure-protocol-registration`（`52ec2c0`）也在远端，**纯协议注册**那条线要用它

---

## 2. 文档地图（**读哪一份，取决于你要干什么**）

| 文件 | 管什么 | 什么时候读 |
|---|---|---|
| **`docs/HANDOVER.md`**（本文件） | 交接 · 全局地图 · 未决问题 | **先读这个** |
| `docs/superpowers/specs/2026-12-03-gptimg2-v1-design.md` | **整体规格**：目标 / 范围 / 契约 / 时序 / 配置 / 对外错误码表 / 风险表 | 想知道「**对外长什么样**」「**什么时候跑哪一步**」 |
| `docs/superpowers/specs/2026-12-04-gptimg2-core-libs-design.md` | ⭐ **我们加的九个库的落地形态**：包名 / 函数签名 / 依赖图谱 / 使用示例 / 逻辑细节 | **要写代码时**（这是实现的唯一依据） |
| `docs/superpowers/plans/2026-12-04-gptimg2-v1-implementation.md` | ⚠️ **已作废**（设计定稿前抢跑的旧计划） | 不用看，只当历史 |
| `tools/credscan.py` | 凭据扫描脚本（提交前跑，应 0 命中） | 每次提交前 |

⚠️ **两份 spec 的关系**：**core-libs 是 spec 的展开**（spec 说「要什么」，core-libs 说「代码长什么样」）。
core-libs §9 列了**十一处**与 spec 的冲突及改法 —— **以 core-libs 为准**（那是最后改的）。

---

## 3. 项目一句话 + 三层架构

> **「一号一 IP 一 指纹一 profile」** —— 账号一旦入场，身份就固定下来，后续所有操作基于同一份身份。

| 层 | 内容 | 怎么处理 |
|---|---|---|
| **L0 基础设施** | `auth` `register` `browserfp` `httpclient` `imgapi` `util` `token` `usage` `limiter` | **从 gptrgtry 搬**（改 import 路径） |
| **L1 我们加的** | `identity` `queue` `worker` `accountpool` `proxy` + `imagesize` `refimage` `imgjob` `imgurl` | ⭐ **本项目的全部价值在这层** |
| **L2 编排** | `gateway`（搬+改）`app` `web` `cmd/gptimg2` | 搬 |

⚠️ **`internal/pool` 整套不搬**（D1）—— DB 租约模型与内存热池根本冲突；
状态机我们**重写一遍，但语义逐字一致**（`Account`/`Status`/`Trigger`/`Params`/`Transition`/`Step`/`Store` 这些**类型名照抄**）
⇒ 这样搬过来的 `cmd/gateway` **只改 import 路径就能编译**。

---

## 4. 我们加的九个库（图谱）

| 库 | 一句话 | 依赖谁 |
|---|---|---|
| `internal/identity` | **一号一 IP 一 指纹一 profile** 的代码化：身份档案 + **三个客户端工厂**（登录 / 刷 token / 生图 共用同一套） | `browserfp` `httpclient` `auth` `imgapi`（L0） |
| `internal/queue` | 一个**不认业务**的 FIFO 队列库 | 无 |
| `internal/worker` | 一个**不认业务**的「投递 → 消费 → 巡检 → 看门狗」闭环框架 | 无 |
| `internal/accountpool` | 账号池：模型 + 状态机 + 存储 + 内存热池 + 三类 worker 的业务处理 | `queue` `worker` `identity` |
| `internal/proxy` | 代理池：**来源 → 分配（两层）** | 无业务依赖 |
| `internal/imagesize` | **只读图片文件头**解析宽高与类型（零依赖、内存与图大小无关） | 无 |
| `internal/refimage` | 参考图：校验 → 落临时文件 → 调上游三步 → 记账 → 清理 | `imagesize` `imgapi` |
| `internal/imgjob` | 生图编排：校验参数 → 拆 n 个子请求 → **先取 n 个号** → 并行 → 聚合 | `accountpool` `refimage` `imagesize` |
| `internal/imgurl` | **我们自己的**图片下载 URL：HMAC 签发 + 校验（零依赖） | 无 |

**六条依赖铁律**：
① `imagesize`/`imgurl` **零依赖**；② `refimage` **不依赖** `accountpool`（只认「账号 id + 造好的客户端」）；
③ `imgjob` 依赖 `accountpool`（**唯一的依赖倒置风险点**，用接口隔离）；
④ `worker`/`queue` **完全不认识业务**；⑤ `identity` 是**唯一**造客户端的地方（规则复制两份迟早漂）；
⑥ `gateway` **不许** import `accountpool`（池状态用回调传进来）。

⭐ **后四个库（`imagesize`/`refimage`/`imgjob`/`imgurl`）是 2026-12-04 追加的** —— 支撑「参考图上传 + 返回可下载的 URL」这条链路。

---

## 5. 已定的决定（**全部已拍板，不用重新讨论**）

### 5.1 结构性（D1–D5）

| # | 定稿 |
|---|---|
| **D1** | `internal/pool` **不搬** —— 状态机重写，类型名照抄 ⇒ 搬过来的 gateway 只改 import 路径 |
| **D2** | 队列**不去重** —— handler 的二次判定已经保证幂等 |
| **D3** | 续期通道并发数**固定 1** —— refresh token 轮换 ⇒ 并发续期 = 误杀好号 |
| **D4** | 「退场通道」**改名「状态通道」** —— 它也承载「成功写回 fresh」 |
| **D5** | 巡检**每类 5 条（合计 15）** —— 共享预算会让「清孤儿」挤掉「找待续期」 |

### 5.2 细节（D6–D13）

| # | 定稿 |
|---|---|
| **D6** | 快照**不带** refresh_token —— 只在续期 worker 里现读 ⇒ 规避「拿着已轮换的旧 token 续期 ⇒ 好号被判 dead」 |
| **D7** | 429 查不到额度 ⇒ 重试 1~2 次；**401 ⇒ 落 need_refresh**（不是额度问题）；还查不到 ⇒ **cooldown** |
| **D8** | 续期后队列快照用 `UpdateIf` **原地改**（位置不变）；inflight 的号用 `RecordPendingToken` |
| **D9** | `Lease{Snapshot, Client}` —— 请求线程拿不到 refresh_token；client 由池子建一次（顺带修好「每请求换指纹」） |
| **D10** | 模板库 **12 个模板全保留**，UA 版本统一到 146，改名 + 加 `TLSProfile` 字段 ⇒ 将来出新版只加模板不改代码 |
| **D11** | 导入**两阶段**：并发登录（事务外）→ 剔除重复邮箱 → **单事务批量写** |
| **D12** | **不记「已跑过号」的出口** —— 我们的出口是按 email 派生的专用身份（不是公用池 IP）⇒ `Exclusion` 整套取消 |
| **D13** | 新增 `internal/identity` —— 身份档案 + 三个客户端工厂 ⇒ 「一号一身份」在结构上没法不一致 |

### 5.3 其它（O1–O16）

| # | 定稿（摘要） |
|---|---|
| **O1** | 控制台 = 单页 HTML（`embed`，原生 JS，**无 npm 构建**）+ `/admin/*` JSON API（`ADMIN_TOKEN` 鉴权，同端口） |
| **O2** | 多图**并行**；**等全部完成、全成功才 200**；已成功的张数**如实记 usage**。`n` 上限：b64 ≤ **4** / url ≤ **10** |
| **O3** | `register`+`mailbox` **搬进来但不接线**；清单 JSONL 扩展成能携带身份 |
| **O4** | 代理库 file 型**不做出口去重 / 不做跨进程状态 / 不做探活** ⇒ **取用层取消，从三层变两层** |
| **O5** | 补号：① 批量（`gptimg2 import`，先实现）② 单个（控制台表单，预留） |
| **O6** | `response_format` 用 OpenAI 标准；⚠️ `url` 模式**改判**成**返我们自己签的 URL**（`/v1/files/{token}`，不落盘） |
| **O7** | apikey = `gsk_<32位随机>`，**只存 SHA-256 哈希**；只做速率限流，不做总额度；明文只显示一次 |
| **O8** | 用量口径 = **子请求粒度 + `request_id`**；调用数 / 成功图数 / 失败数 |
| **O9** | 参考图**做**：`/v1/images/edits` + `generations` 也收 multipart；**远程 `image_url` 也做**（代理拉取） |
| **O10** | 四道闸：≤ **10 MiB**（超 ⇒ **413**）· mime ∈ {png,jpeg,webp}（**以文件头实测为准**）· 宽高各 ≤ **4096 px** · 数量 ≤ 2 |
| **O11** | **实现**：`size`（→`aspect_ratio`）· `quality`（→prompt 软实现）· `image_url`（→代理拉取）。**400**：`mask`/`stream`/`input_fidelity`/`background`/`output_format`/`output_compression`/`partial_images` |
| **O12** | ⭐ **先取 n 个号再干活** —— `AcquireN` **全有或全无** ⇒ 取不到就 **503，一个上游调用都没发生** |
| **O13** | 上游会话也删 —— ⚠️ **缓存期内不删**（否则「凭会话 ID 找回」落空）；到期才删；b64 不缓存 ⇒ 生成完就删 |
| **O14** | 上游云存储**两段式**：先同步清单、再批量删（删除要清单才有的三个字段） |
| **O15** | `image_url` **我们**用账号身份的代理拉 + SSRF 七道闸（禁跟随重定向 / 私网拒绝 / …） |
| **O16** | 缓存开关 `cache_mode: "url"(默认) \| "all"` + **会话 ID 找回**（`X-Gptimg2-Session-Id` → `GET /v1/sessions/{id}`） |

---

## 6. 上游接口清单

### 6.1 实证过的（**可以照着写**）

| 用途 | 端点 | 要点 |
|---|---|---|
| 拿文件 id + 上传地址 | `POST /backend-api/files` | body **只有五个字段**：`file_name`/`file_size`/`use_case:"multimodal"`/`width`/`height` ⇒ 返 `{file_id, upload_url}` |
| 传字节 | `PUT upload_url` | **裸字节**、单次 Put Blob；头 `X-Ms-Blob-Type: BlockBlob`/`X-Ms-Version: 2020-04-08`/`Content-Type`/`Origin`/`Referer`/`User-Agent`。⚠️ **必须同一个客户端**（同代理同指纹） |
| 标记上传完成 | `POST /backend-api/files/{file_id}/uploaded` | body `{}` |
| **列云存储** | `GET /backend-api/files/library/nodes` | query：`entry_surface=library`/`include_hidden_files=false`/`include_files=true`/`include_saved_entities=true`/`defer_sharing_badges=true`/`include_sites=false`/`include_folder_counts=false`/`include_onedrive=false`/`hydrate_folder_thumbnails=true`。⇒ **cursor 分页**（页数上限 10）⇒ 每项给 `file_id`/`library_file_id`/`parent_directory_id`/`file_name`/`mime_type`/**`file_size_bytes`**/`state`/`trashed_at` |
| **批量删** | `POST /backend-api/files/library/files/delete-batch` | body `{"files":[{library_file_id,file_id,parent_directory_id,file_name}]}` ⇒ 返**逐条** `success`/`status_code` ⇒ ⚠️ **可能部分失败** |
| 拿下载地址 | `GET /backend-api/files/download/{file_id}?download_intent=false&inline=true&conversation_id={id}` | 返 JSON 含 `download_url`（指向 `chatgpt.com/backend-api/estuary/content?...`），⚠️ **需要 Bearer** ⇒ 所以我们必须自己签 URL |
| 删会话 | `DELETE /backend-api/conversation/id/{conversation_id}` | ⚠️ **是否连带删附件未实测**（U11） |

### 6.2 上游硬约束（踩过才知道的）

| 约束 | 后果 |
|---|---|
| `prepare_image_upload_ids` **最多 2 个**，≥3 ⇒ **422** | 一次最多 **2 张**参考图 |
| `file_id` **同账号跨请求可复用，跨账号不可用** | n 个子请求分给 n 个账号 ⇒ **n×m 次上传** |
| `asset_pointer` 前缀 = **`sediment://`**（抓包实证；`file-service://` 只在解析侧被认过） | 发送侧只用 `sediment://` |
| 上游云存储**每账号 500MB** | 不及时删 ⇒ 「号看着还活着、但生不了图」 |
| `image_generation_settings.aspect_ratio` 在**消息 metadata** 里（**没有 `size` 参数**） | `size` ⇒ 映射成 `aspect_ratio` |
| 上游**没有** `quality` 参数 | `quality` ⇒ 拼进提示词软实现 |

---

## 7. 凭据纪律（**红线，违反即泄露**）

1. **真实凭据只从命令行、环境变量、邮箱清单来**。
2. **代码 / 测试 / 文档 / 提交里不出现**真实邮箱、密码、token、cookie。
3. 真实清单（`outlook.txt`、代理池文件、本地配置）**都在 `.gitignore` 里**（已经配好）。
4. **错误文本里不回显凭据**。
5. 提交前跑 `python tools/credscan.py` ⇒ 应 0 命中（占位邮箱 `example.com`、`noreply@anthropic.com`、头名 `oai-did` 是正常的）。

⚠️ **`.gitignore` 已覆盖**：账号清单 / 代理池文件 / `data/` / `*.db` / `.env` / `config/*.local.yaml` / 抓包证据（`*.har`/`captures/`）。
⚠️ **代理池文件可能含出口账号口令** ⇒ 一定不入库。

6. ⚠️ **脱敏替换表也不入库**：`tools/secret_map.local.json`（已 gitignore）。
   替换表里写的就是「要删掉的真值」——把它硬编码进工具等于把真值抄了一份进仓库。
   查找顺序：`$GPTRGTRY_SECRET_MAP` → `tools/secret_map.local.json` → `tools/secret_map.example.json`（占位符）。
   **换机后第一件事：把 `secret_map.example.json` 复制成 `secret_map.local.json` 填上真值。**

7. ⚠️ **明文 grep 不足以证明干净** —— 编码过的真值照样泄露。
   `sentinel` fixture 的 `requirements` 是 `base64(JSON)`，**真实 sid 就在第 14 个字段里**，
   明文搜不到，base64 解一下就出来了 ⇒ 提交前跑 `python tools/scan_b64.py <仓库>`。

---

## 8. ⚠️ 未决问题（换机后第一件事就是拍这些）

### 8.1 等你拍板的（设计已写进文档，但没得到明确确认）

| # | 问题 | 我的建议 |
|---|---|---|
| **Q1** | **`upstream_files.api_key_id` 这一列认不认？** | **要**。没有独立会话表 ⇒ 归属校验只能落在每行上。省了就是越权：任何持有有效 key 的人拿别人的 `session_id` 就能取图 |
| **Q2** | `files.retention`（上游保留期）**默认 24h 还是 1h**？ | 24h；1h 作为另一个档位 |
| **Q3** | `files.cache_mode` 默认 `"url"` 认不认？`"all"` 这个档要不要？ | 保留 `"url"` 默认 + `"all"` 可选 |
| **Q4** | `files.url_ttl` 默认 **1h** 认不认？ | 1h（必须 ≤ retention） |

### 8.2 未实测的风险（**U8–U11 是真洞**）

| # | 风险 | 建议 |
|---|---|---|
| **U8** | **DNS rebinding 残余** —— DNS 是代理侧解析的 ⇒ 我们的 IP 预检可被绕过 | 缓解：禁跟随重定向 + 限大小 + 走第三方受控出口。**未完全消除** |
| **U9** | 清单条目的 `state` / `trashed_at` 语义 | 同步时跳过 `trashed_at != null`；只对 `state=='ready'` 发删除 |
| **U10** | **半截上传的文件可能不在 library 清单里**（步 2 失败 ⇒ 上游没登记）⇒ 清单删不到 | 缓解：用同一 `upload_url` 重传（Put Blob 覆盖 ⇒ 幂等）；再失败就记账 + 告警 |
| **U11** | ⭐ **删上游会话是否连带删附件？** | **换机后第一个实测就做这个** —— 若是 ⇒ b64 模式可以省掉逐文件删（省一批上游调用） |

---

## 9. 换机后的操作步骤

```bash
# ① 克隆两个仓库（gptrgtry 是私有的 ⇒ 先确保 GitHub 账号已登录：ssh -T git@github.com）
git clone git@github.com:lingoox/gptimg2.git
git clone git@github.com:lingoox/gptrgtry.git
cd gptrgtry && git checkout worktree-feature+p2-imgapi-fingerprint-templates

# ② 读交接
cd ../gptimg2 && cat docs/HANDOVER.md

# ③ 读规格（对外契约）
#    docs/superpowers/specs/2026-12-03-gptimg2-v1-design.md

# ④ 读核心库设计（实现的唯一依据）
#    docs/superpowers/specs/2026-12-04-gptimg2-core-libs-design.md

# ⑤ 拍板 §8.1 的 Q1–Q4  ⇒ 改两份文档

# ⑥ 重写实现计划（旧的已作废）：
#    docs/superpowers/plans/2026-12-04-gptimg2-v1-implementation.md
#    用 superpowers:writing-plans 技能，按最终设计重写

# ⑦ 开始实现
```

⚠️ **别忘了环境**：`GITHUB_TOKEN` 不需要（用 SSH）。
⚠️ **真凭据**在新机器上要重新准备（`outlook.txt` / 代理池文件 / 环境变量）—— **它们从来没进过 GitHub**。

---

## 10. 关键表的最终形态（`upstream_files`，唯一真相在 core-libs §4.13.5）

**一张表覆盖三个维度**：

| 维度 | 列 | 索引 | 用途 |
|---|---|---|---|
| **账号** | `account_id` | `idx_uf_account` | **封号 ⇒ 清空这个号的所有资源**；存储压力统计 |
| **会话** | `session_id` | `idx_uf_session` | **查某次会话返回了哪些图**（找回） |
| **缓存时间** | `expires_at` | `idx_uf_live` | **查该删的** |
| 归属 | `api_key_id` | `idx_uf_key` | 会话找回时校验「这个会话属于你」 |

其它关键列：`file_id`（⚠️ **裸 id，不带 `sediment://`**）· `image_type`（`'upload'`/`'download'`）·
`conversation_id` · `library_file_id` / `parent_directory_id` / `file_name`（**只有同步后才有，删除要用**）·
`file_size_bytes`（⚠️ **= 上游的 `file_size_bytes`，唯一真相**）· `state`（`reserved`/`ready`）· `created_at`/`synced_at`/`deleted_at`。

⭐ **记账必须提前到「拿到 `file_id` 的那一刻」**（步 1 返回就写，`state='reserved'`）
—— 步 1 之后上游文件已存在、已占配额；晚记 ⇒ 崩在传字节时就永远找不到它 ⇒ 白占账号的 500MB。

---

## 11. 时间线（怎么走到今天的）

| 日期 | 事件 |
|---|---|
| 2026-12-03 | v1 规格起草：三层划分、代理库、账号池、内存热池 + worker 通道、网关对外契约、控制台 |
| 2026-12-03 | 核心库设计：D1–D13 全部拍板（队列库 / worker 框架 / 账号池状态机 / identity 库） |
| 2026-12-04 | 挖上游协议：生图请求体 · `size`→`aspect_ratio` · `quality`→prompt · 参考图三步上传 · `prepare_image_upload_ids ≤ 2` |
| 2026-12-04 | 挖上游云存储：**清单接口 + 批量删除接口** ⇒ U1 解 ⇒ 设计成**两段式**（先同步、后删） |
| 2026-12-04 | 追加四个库：`imagesize` / `refimage` / `imgjob` / `imgurl`（参考图 + 我们自己的下载 URL） |
| 2026-12-04 | 「返上游 URL」改判成「返我们自己签的 URL」（上游 URL 要 Bearer）⇒ `imgurl` 诞生 |
| 2026-12-04 | 远程 `image_url` 从「不做」改成「**做**」（我们代理拉 + SSRF 七道闸）⇒ 记 DNS rebinding 残余风险 U8 |
| 2026-12-04 | 记账时机从「上传后」提前到「**拿到 file_id 那一刻**」⇒ U10（半截文件） |
| 2026-12-04 | 新增**缓存开关 + 会话 ID 找回** ⇒ 一张 `upstream_files` 覆盖账号/会话/缓存三个维度 ⇒ **删掉独立的会话表** |
| 2026-12-04 | **换机存档**：写 `.gitignore` + 凭据扫描脚本 + 本交接文档 → 推 GitHub（`gptimg2` 新建公开仓；`gptrgtry` 早已在 GitHub 上且已同步） |

---

## 12. 一句话记住的十条

1. **一号一 IP 一 指纹一 profile**，入场时分配，终生不变。
2. **`internal/pool` 不搬**，状态机重写但**类型名照抄** ⇒ 搬过来的 gateway 只改 import 路径。
3. **先取 n 个号，后干活** —— 全有或全无 ⇒ 503 发生时**一个上游调用都没发生**。
4. **上游 URL 要 Bearer** ⇒ 我们自己签 URL（`/v1/files/{token}`）。
5. **参考图 ≤ 2 张**（上游 `prepare_image_upload_ids` 硬上限），四道闸我们比 chatgpt2api 强。
6. **`file_id` 是账号态** ⇒ n 个子请求 ⇒ **n×m 次上传**。
7. **`file_id` 存裸值**（不带 `sediment://`）⇒ 正好对上上游清单的 `file_id`。
8. **删上游文件要清单才有的三个字段** ⇒ **先同步清单、再批量删**（批量**可能部分失败**，要逐条判）。
9. **记账提前到拿到 `file_id` 的那一刻** ⇒ 崩在上传中途也知道它，能删。
10. **一张 `upstream_files` 覆盖账号 / 会话 / 缓存三个维度** —— 别再想加第二张表。

---

## 13. 附录：gptrgtry 转公开（2026-12-04）

用户要求把 gptrgtry 从私有改成 public。方案 **A′：原仓库脱敏 + 只重写敏感路径的历史**。

### 13.1 处理掉的真值（6 项）

| 真值 | 是什么 | 换成 |
|---|---|---|
| `223.74.62.121` | 作者家庭宽带公网 IP（直连出口） | `203.0.113.121` |
| `156.229.165.170` | 真实代理出口（美国 LA） | `203.0.113.170` |
| `154.83.86.116` | 真实代理出口（香港） | `203.0.113.116` |
| `ac19109d-9ea9-…-fe3d436da4e1` | 真实 OpenAI SDK 会话 id（`this.sid`） | 全零 UUID |
| `72129641-c788-…-c168e519b50b` | 真实 device_id（sentinel fixture） | 占位 UUID |
| `htkai1@outlook.com` | 作者真实邮箱 | GitHub noreply 占位 |

`203.0.113.0/24` 是 RFC 5737 文档专用网段 ⇒ 永远不可路由，天然的占位符。

### 13.2 ⭐ 最容易漏的一处：base64 里的真值

`sentinel` 抓包 fixture（`internal/sentinel/testdata/sentinel_20260810913b.json`）的
`requirements` 字段是 `base64(JSON 数组)`，**第 14 个字段就是真实 sid**。
明文 grep 一个字都搜不到 —— 第一次脱敏就是漏了它，导致
`TestParseTurnstileRequirementsProfile` 挂掉。

修法（`tools/redact_fixture.py`）：

1. 解开 `requirements` → JSON 数组 → `[14]` 换成占位 UUID → 重新 base64；
2. ⚠️ **三段 dx（`collector_dx` / `snapshot_dx` / `turnstile_dx`）必须用新的 requirements 重新加密**
   —— 上游编码是 `dx = latin1Base64(明文 XOR requirements)`（循环 XOR）。
   只换 requirements 不重算 dx ⇒ 抓包字节码解不开 ⇒ 回归测试全挂。
   做法：`oldPlain = decode(oldDx) XOR oldReq`；`newDx = encode(oldPlain XOR newReq)`；
   脚本带「明文逐字节一致」自检。
3. `device_id` 是明文真值，直接换。

### 13.3 扫描工具（都在 `tools/`）

| 脚本 | 干什么 |
|---|---|
| `credscan.py` / `scan_gptrgtry.py` / `scan_capture.py` | 明文凭据扫描 |
| `audit_public.py` | 深度审计：真 JWT / cookie 值 / 私钥 / 公网 IP / UUID 实值（占位符自动排除） |
| `scan_b64.py` | ⭐ **base64 感知扫描** —— 专抓「编码后藏真值」 |
| `inspect_fixture.py` | 把 fixture 里每个 base64 字段解出来看 |
| `redact_fixture.py` | fixture 脱敏（见 13.2） |
| `redact.py` / `secretmap.py` / `make_sedfile.py` | 替换表加载 + 生成 filter-branch 的 sed 片段 |

### 13.4 历史重写

- `git filter-branch --index-filter` + `-- --all`（834 个提交，跑了约 1.5 小时）。
  ⚠️ `--index-filter` 只对**命中路径**动手，没碰过的 commit 保持 hash 不变。
- 历史里的 fixture 只有 1 个版本 ⇒ 只需重写 1 次。
- 事后：`git update-ref -d refs/original/*` + `git reflog expire --expire=now --all` + `git gc --prune=now`。
- ⚠️ **gptimg2 自己也中过招** —— 第一版 `tools/redact.py` 把真值硬编码在替换表里，
  扫描自己命中自己 ⇒ 改成从 gitignore 的本地文件读，并重写了 gptimg2 的历史。

### 13.5 验证口径

```bash
# 1) 历史里每个真值都搜不到
for v in <6 个真值>; do git log --all --oneline -S"$v" | wc -l; done   # 全 0
# 2) 工作树明文 + base64 都没有
python tools/scan_b64.py <仓库>
# 3) 代码还是好的
go build ./... && go vet ./... && go test ./... -count=1
```

### 13.6 备份

| 文件 | 内容 |
|---|---|
| `_transfer/gptrgtry-prepublic-2026-12-04.bundle` | ⭐ **脱敏前的完整历史**（含真值，**绝不能上传/公开**） |
| `_transfer/gptrgtry-redacted-2026-12-04.bundle` | 脱敏后、重写前的历史 |
| `_transfer/sentinel_fixture.backup.json` | 原 fixture |
| `_transfer/filter_redact.sh` / `purge_gptimg2.sh` | 两个 filter-branch 的 index-filter 脚本 |
