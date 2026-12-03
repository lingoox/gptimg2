# gptimg2 v1 —— 生图网关 + 多账号池自动续航（设计）

> 状态：**设计稿，待用户逐项确认**。
> 日期：2026-12-03
> 起点：`D:\lingoox_workspace\gptrgtry` 的 `worktree-feature+p2-imgapi-fingerprint-templates` 分支（比 master 多 471 个 commit）。

---

## 1. 背景

`gptrgtry` 已经把「纯协议注册 / 登录 / 生图」三件事跑通了，并且把生图核心（`internal/imgapi`）、账号池（`internal/pool`）、网关层（`internal/gateway`）、访问令牌（`internal/token`）、用量落库（`internal/usage`）全都写完并测绿。

但**没有可运行的网关入口**（`cmd/gateway` 不存在），也**没有账号入场的通路**（没有把账号清单导进池子的命令）。这两块是「库」到「服务」之间的最后一步。

`gptimg2` 是一个**新仓库**：把这些已验证的库搬过来，补齐入口与编排，做成一个能长期跑的服务。

### 1.1 从 gptrgtry 搬什么

| 类别 | 包 | 规模 |
|---|---|---|
| **搬** | `browserfp` `fingerprint` `prooftoken` `turnstile` `so` `sentinel` `httpclient`(+`bogdanfinn`) `pkce` `totp` `auth` `proxy` `util` `imgapi` `pool`(+`sqlite`/`errmap`/`imgquota`/`authrefresh`) `token` `usage` `register` `mailbox`(+`mailclient`) | ≈ 43k 行（含测试） |
| **不搬** | `cmd/regtest`（gptrgtry 自己的测试 CLI，与服务无关） | — |
| **新写** | `internal/queue`（通用队列库）`internal/app`（装配层）`internal/config` `internal/web`（控制台）`cmd/gptimg2`（单二进制 + 子命令） | 全新 |

> `register` + `mailbox` 这轮补进来 —— 注册流程需要邮箱验证码（`mailbox` 走第三方邮件服务）。

**搬运时的机械改动**（不涉及设计，只涉及文本）：

- 模块名 `gptrgtry` → `gptimg2`；所有 import 路径 `gptrgtry/internal/…` → `gptimg2/internal/…`；
- `go.mod` 重写：外部依赖只剩 `github.com/bogdanfinn/fhttp`、`github.com/bogdanfinn/tls-client`、`github.com/google/uuid`（`tiktoken-go` 若无人用则去掉）；
- 拷进来的文件保持**原样**，不重排、不重构 —— 搬进来的第一件事是「测试全绿」，不是「顺手改好」。

### 1.2 新仓库的一个白捡好处

新仓库从零 `git init`，**不继承 gptrgtry 那 6 个含真实凭据的历史提交**。
gptrgtry 里挂着的 `P0-8` / `X-1`「git 历史凭据残留」问题在这里直接消失（改密码仍建议做，但不影响新仓库）。

---

## 2. 范围

### 2.1 v1 包含

| 阶段 | 内容 |
|---|---|
| **0 · 底座** | 搬包 → 新模块；`cmd/gptimg2` 骨架；配置文件；`internal/app` 装配层；`serve` 能起来 |
| **1 · 账号入场** | 注册 + 登录 + 粘性出口 + 指纹固定 → 落库。**「一号一 IP 一 指纹」的契约在这一步立住** |
| **2 · 生图闭环** | 队列取号 → 单图 → 网关对外 → 多图拆分 → usage → 额度巡检 + 续期 worker |
| **3 · 两个库** | `internal/queue` 通用队列库（独立交付，账号池暂不接）· `internal/proxy` 扩成来源/分配/取用三层（`FuncProvider` + `FileAllocator` + resin/ipv6 配置块） |
| **4' · 最小控制台** | web：账号列表 / 池状态 / 容量 / apikey 管理 / 加账号 |

### 2.2 v1 不包含（但技术方案已探明，见 §9）

分布式控制面（P5）· 改图 / 图生图（参考图上传）· 可观测性指标 · 手机短信 · 账号健康探针 worker · IPv6 代理服务端

---

## 3. 核心契约：一号一 IP 一 指纹

这是整个系统的地基。**账号一旦进入系统，身份就固定下来，后续所有操作都基于同一份身份。**

| 维度 | 绑定物 | 存放位置 |
|---|---|---|
| 出口 IP | 粘性网关的**身份**（`platform.account` 或 v6 的 `s-<hash>`） | `accounts.proxy_url` + `accounts.proxy_identity` |
| 浏览器画像 | 指纹**模板 id**（append-only，8~12 条） | `accounts.fingerprint_id` |
| 设备标识 | **每号唯一的 `device_id`** | `accounts.device_id`（UNIQUE） |
| 会话标识 | 每号唯一的 `session_id`（≠ device_id） | `accounts.session_id` |

### 3.1 三条铁律

1. **模板可以共用，`device_id` 绝不能共用。** `device_id` 进 25 字段 `[14]`、`oai-device-id` 头、`oai-did` cookie、sentinel 请求体的 `id`。两个号共用一个 device_id = 「同一台机器登了两个号」，比共用指纹严重得多。
2. **模板 id append-only**：改一条 = 新增一条新 id。改了老模板 → 已绑定的老账号指纹跟着变 → 同一账号注册一套、生图另一套 —— 比指纹随机更可疑。
3. **出口身份由账号派生**（`sha256(email)` 前 12 位），不是随机 —— 重试同一个号必须落回同一个出口。

### 3.2 指纹模板库

`internal/browserfp/templates.go`（已存在，append-only）。构造时逐条断言自洽：

- UA 平台 ↔ `navigator.platform`（`Windows NT` → `Win32`）
- 语言 ↔ 时区 ↔ 时区偏移（`zh-CN` → `Asia/Shanghai`）
- WebGL vendor ↔ renderer 成对
- 硬件档位（`DeviceMemory`/`HardwareConcurrency`/`JSHeapSizeLimit`）合理

**注册域与生图域用同一个模板的 UA**：`internal/auth` 的 `Config.UserAgent` 传模板 UA，而不是它默认的 Chrome/146 硬编码 —— 否则注册是一套浏览器、生图是另一套。

---

## 4. 代理库

`internal/proxy` 分三层，v1 把这三层补齐。

```
来源层（只读，回答「有哪些代理」）
  ├─ FileProvider   静态：文件里的一批            ← 已有
  ├─ APIProvider    静态：远端拉一批              ← 已有
  └─ FuncProvider   动态：func(ctx, identity) → 代理链接   ← 新增
       ├─ resin 式：用户名 {platform}.{account}，口令 = 网关 token
       └─ v6 式：  用户名 s-{sha256(email)前12}，服务端哈希映射到段内 IPv6
                  ⚠️ 两者在客户端是**同一个接口**，只是身份模板不同

分配层（管理，回答「谁用哪条」）
  └─ Allocator: Allocate(email) / Release(email) / List()
       ├─ EmailAllocator  粘性型（动态生成）：email → 身份 → URL，同号永远同出口
       └─ FileAllocator   静态型的管理版：顺序发牌，绑定落账号行   ← 新增
       ⚠️ **多源有序降级**：来源是一个**有序列表**，前一个源不可用就退到下一个

取用层（已有）：Pool —— 探活 + 出口 IP 去重 + 跨进程状态
```

### 4.1 两种粘性后端，同一个客户端接口

| 后端 | 形态 | 身份怎么表达 | 配置字段 |
|---|---|---|---|
| **resin 式** | 一个网关入口，平台 + 账号 + 口令 | 用户名 = `Platform.Account` | `url` `platform` `token` |
| **v6-proxy 式** | 本机 HTTP 代理端口，后端是 IPv6 段 | 用户名 = `s-<sha256前12位>` | `url` `token` |

两者在客户端是**同一个接口**（身份进用户名、口令固定 ⇒ 同一个身份永远落回同一个出口）。差别只在身份模板，服务端实现不同。

### 4.2 多源有序：ipv6 优先，resin 备用

来源不是「二选一」，而是**一个有序列表**。分配时按顺序试，前一个源不可用（段没配好 / 探不通 / 分配不到）就退到下一个。

```yaml
proxy:
  sources:
    - type: ipv6                       # 优先
      url: "http://127.0.0.1:33300"    # v6-proxy 本机端口
      token: "${V6_TOKEN}"             # 固定口令，靠用户名区分出口
      # 身份 = "s-" + sha256(email) 前 12 位；服务端按用户名哈希映射到段内一个 IPv6
    - type: resin                      # 备用
      url: "http://127.0.0.1:33300"    # 网关入口
      platform: "US"                   # 进身份 {platform}.{account}
      token: "${RESIN_TOKEN}"          # 网关口令
    - type: file                       # 静态候选池（只读）
      path: "./data/proxies.txt"
```

⚠️ **`token` 一律走环境变量**，配置文件里只写 `${VAR}`。

⚠️ **resin 的 `platform` 是单个值，只透传** —— resin 的 ip 区域（节点组）在 **resin 自己的管理页面**里配置，我们这边**动不了、也不该动**。

### 4.3 文件型：只读，不建库存表

**代理池文件是「候选池」，只读。** v1 **不新建 `proxy_entries` 之类的库存表**：

| 动作 | 落在哪 |
|---|---|
| 分配一条代理给账号 | DB：账号行的 `proxy_url` / `proxy_identity` |
| 「这条代理给了哪些号」 | DB：反查账号表 `WHERE proxy_url = ?` |
| 探不通的代理 | **不标记** —— `Pool.Next` 每次分配时探活，探不通就跳过继续找下一条 |
| 控制台增删代理条目 | ❌ 不做 —— 文件不写回 |

**为什么不建库存表**：库存表唯一不可替代的价值是「控制台看得到代理池明细」+「坏代理不用反复探」，而前者是锦上添花、后者 `Pool.Next` 的既有行为已经覆盖（只是多重探几次）。不值得为它引入一张要跟文件同步状态的表。

**为什么不写回文件**：多进程并发写会把清单写坏；服务崩了可能留下半个文件；格式演进后老文件读不回来。状态落库则天然有事务和并发控制。文件只当「外部提供的候选清单」这一份输入。

### 4.4 纪律


- **必须走代理**：直连 `auth.openai.com` / `chatgpt.com` 必 403。
- **代理地址写错会静默直连** ⇒ 每次装配都要断言 `GetProxy() == 期望值`，否则「一号一出口」的前提就破了而表面看着正常。
- **IPv6 出口也是出口**，风控不区分 v4/v6，一样会被批量停用。
- 出口 IP 在**拿到 token 的那一刻**就要记账，不能等整条流程跑完。

---

## 5. 账号入场

### 5.1 两种清单格式，都支持

```
# A. 分隔符格式（沿用 gptfree.txt 的写法）
email----password----totp_secret

# B. JSONL
{"email":"...","password":"...","totp_secret":"..."}
```

### 5.2 入场流程（每个号串行）

```
读清单 → 解析一行
  → 派生出口身份（sha256(email)）→ 拿到该号的固定出口 URL
  → 分配指纹模板（轮询）+ 生成唯一 device_id
  → 登录 auth.openai.com：密码 → TOTP MFA → access_token + refresh_token
  → 组装 pool.ImportRecord → pool.Importer.Import（一个事务）
失败只记这一行，不中断整批
```

**注册路径**（`register` + `mailbox`）产出同样的 `device_id` + 指纹模板 id，落进注册清单（manifest），后续导入时复用 —— 保证「注册那台设备」和「生图那台设备」是同一台。

### 5.3 三个必须写进注释的坑

1. **不能反复登录同一个号** —— 二次登录会吊销前一次 session 的 token。存活巡检只能走 refresh 探针。
2. **refresh token 每次使用都会轮换** —— 调用方必须用返回的新值覆盖旧值，丢了就等于账号死了。
3. **`device_id` 每号唯一**，模板可共用。

---

## 6. 队列与取号语义

### 6.1 队列

**一个账号同一时刻只被一个请求持有。** 取号 = `pool.Scheduler.Acquire(ctx, candidates)`，用完 `Release(lease, trigger, params)` 按状态机落状态。

- **多图**：控制层把 1 个 n 图请求拆成 **n 个单图请求**，分发给 n 个**不同**的账号（一次请求不重复用号）。
- 代价：**n 倍额度消耗**，延迟取 max 而非 avg。
- 并发上界 = `min(用户设的并发上限, 当前可用账号数)`；常驻内存账号数 = 并发 × 2~3。

### 6.2 HTTP client 生命周期：**per-account，不做全局池**

| 理由 | 说明 |
|---|---|
| cookie jar 是账号态 | 混用就是串号 |
| uTLS 画像绑定模板 | 一个 client 一套 TLS 指纹，中途不能换 |
| 代理绑定账号 | 混用会串出口 |
| 数量天然有界 | 常驻号数 = 并发 × 2~3 ⇒ 同时最多就这么多 client |

补充：

- 一个 client 同一时刻只服务一个请求（账号独占），但**连接跨请求复用**（keep-alive）—— 否则每次重做 TLS 握手，又慢又像机器人。
- ⇒ 在 `pool.Loader` 上加一对回调：**装载号时建 client，换出号时销 client**。
  `imgapi.New()` 现在每次都新建 `bogdanfinn.NewStdClient()`，必须加一层 per-account client 缓存，否则等于每请求换指纹。

### 6.3 通用队列库 `internal/queue`（v1 新写）

一个**通用、并发安全、与账号无关**的队列库。v1 先把库本身落地（带完整单测），**账号池暂不改** —— 等它跑稳了，再考虑拿它做「常驻号内存队列」（动态加载 n×2~3 时就不用每次查 SQLite）。

```go
package queue

type Queue[T any] struct{ ... }

func New[T any](cap int) *Queue[T]                          // cap<=0 = 无界
func (q *Queue[T]) Push(item T) bool                        // 有界且满 ⇒ false
func (q *Queue[T]) Pop() (T, bool)                          // 非阻塞
func (q *Queue[T]) PopWait(ctx) (T, error)                  // 阻塞：等元素 / ctx 取消 / 关闭
func (q *Queue[T]) PopIf(ctx, pred func(T) bool) (T, error) // 谓词取
func (q *Queue[T]) Len() int
func (q *Queue[T]) Close() error                             // 唤醒全部等待者
```

**语义取舍（库的立身之本）**：

| 语义 | 决定 | 为什么 |
|---|---|---|
| 公平性 | 严格 FIFO，先来先到 | 不给号的人插队会饿死 |
| 谓词取不丢件 | 不满足的元素进 pending 暂存，取到目标后**按原序放回队头** | 跳过一个冷却中的号不能把队列顺序搅乱 |
| 关闭语义 | `Close()` 后 `PopWait` 返回 `ErrClosed`；`Push` 返回 false | 服务停机时不能有一堆请求永久挂着 |
| 实现 | `mutex + sync.Cond`，**不用 channel** | 有界 + 谓词 + 关闭三件事用 channel 很难写干净 |
| 泛型 | `Queue[T any]`，不绑账号 | 账号池、代理池、任务队列都能用 |

**v1 不接进账号池** —— 现有 `pool.Scheduler.Acquire/Release`（SQLite 取号 + 租约）是已测绿的，v1 不动它。队列库先作为独立组件交付。

### 6.4 账号生命周期：退场与补号

**先厘清「队列」是什么**：v1 里账号池**不是内存队列**，而是 **DB 里的状态集合**。

| 动作 | 实质 |
|---|---|
| 「进队列」 | 状态变成 `fresh` ⇒ 自动进入 `ListCandidates` 的候选集 |
| 「出队列」 | 状态变成非 `fresh` ⇒ 自动退出候选集 |
| 取号 | `ListCandidates`（**只返回 fresh**，按 `used_count` 升序 ⇒ 用得最少的先出去 = 轮换）→ `AcquireLease` |

「补号进队列」= 落库且状态为 `fresh`；「退场」= 状态改成非 `fresh`。**不需要任何额外的入队/出队动作** —— 这是把状态做成唯一真源的回报。

#### 6.4.1 退场的三种语义（要分清）

| 类型 | 状态 | 参与取号 | 需要人工 | 资源处置 |
|---|---|---|---|---|
| **暂停（可自愈）** | `cooldown` / `quota_exhausted` / `suspect` | ❌ | ❌ | 资源全留，状态到期自动回 `fresh` |
| **真退场（等人工）** | `dead`（续期失败）/ `banned`（403 超阈值） | ❌ | ✅ | 释放租约 · 销毁 client · **出口记为「已跑过号」** |
| **人工退场** | `disabled` | ❌ | ✅（人工解禁） | 同上 |
| **抹除** | 行删除 | — | ✅ | 物理删除 + 抹掉 token（仅凭据泄露时用） |

⚠️ **`banned` / `dead` / `disabled` 没有到期时间**，只能人工处理 —— 这三个状态**不在** `pool.ExpiringStatuses` 里。

#### 6.4.2 退场时必须释放的资源（最容易漏的一条）

| 资源 | 处置 | 为什么 |
|---|---|---|
| 租约 | `ReleaseLease` | 否则号永远占着 |
| per-account HTTP client | 销毁（关连接） | 否则连接和指纹画像泄漏在内存里 |
| **出口 IP** | **记入「已跑过号」集合** | ⚠️ **这个出口不能再给别的号用** —— 一号一出口 |
| 代理绑定字段 | **保留**在账号行 | 审计用：死在哪条出口上要看得到 |
| 指纹模板绑定 | 保留 | 模板是共享资产，不是号私有的 |
| 凭据 | 保留（审计） | 只在「抹除」时删 |

#### 6.4.3 退场的触发源

| 触发 | 谁执行 | 动作 |
|---|---|---|
| 上游 429 | 请求线程 | `ReleaseLease(next=cooldown, until=retry_after)` |
| 上游 401 | 请求线程 | `ReleaseLease(next=need_refresh)` → worker 2 续期 |
| 续期失败 | worker 2 | `SetStatus(dead)` + 释放资源 |
| 上游 403 | 请求线程 | `IncrementForbidden` → 超阈值 `SetStatus(banned)` + 释放资源 |
| 额度用完 | 请求线程 | `ReleaseLease(next=quota_exhausted, until=reset_at)` |
| 状态到期 | worker 3 `ExpiryScanner` | `SetStatus(fresh)` + 清 `status_until` |
| 租约超时 | Scheduler | `ReclaimExpiredLeases` → 回 `fresh` |
| 人工禁用 | 控制台 | `SetStatus(disabled)` + 释放资源 |
| 人工解禁 | 控制台 | `SetStatus(fresh)`（**见下面的坑**） |

⚠️ **人工解禁 `banned` 号不能直接回 `fresh`** —— 它当初被封，很可能是**它的出口 IP 被牵连**了；直接回池，它绑着同一个出口，大概率再死一次。
⇒ 解禁应当是「**先验证再放回**」：走一次 refresh 探针确认账号还活着，**并且**允许换一条新出口（重新分配代理绑定），再回 `fresh`。

#### 6.4.4 补号进池

**触发源**：`gptimg2 import`（CLI 批量）· 控制台「加账号」（单个，异步任务）。
**v1 不做自动补号** —— 自动注册要消耗邮箱池，且注册出来的号寿命只有 13 分钟~6 小时，不能当产能来源。

```
清单一行 → 解析
  → 分配出口（多源有序：ipv6 → resin → file）
      动态源：身份由 email 派生 ⇒ 同号永远同出口
      静态源：Pool.Next（探活 + 出口 IP 去重 + 跨进程已用检查）
  → 分配指纹模板（轮询）+ 生成唯一 device_id（+ session_id）
  → 登录 auth.openai.com：密码 → TOTP MFA → access_token + refresh_token
  → 组装 ImportRecord → pool.Importer.Import（单事务）
  → 落库为 fresh ⇒ 立刻可被取号
```

**幂等语义**：同 email 重复导入 ⇒ `ErrEmailExists` ⇒ **默认跳过**（不当失败）。
静默覆盖会掩盖操作失误，所以「给死号换 token 复活」要走**显式的 `--reimport`**（覆盖 token + 重置为 `fresh`）。

**并发**：补号要串行还是并行？每个号的登录都走它自己的出口 ⇒ 并发太高会同时撞上游风控。建议**并发 2~4 可配**，默认 2。

**失败处理**：一行失败不影响整批；失败原因分类记录（登录失败 / MFA 失败 / 代理不可用 / 出口重复 / 邮箱已存在）。

#### 6.4.5 需要新增的存储能力

`pool.Store` 接口现在**没有删除方法**。v1 要做「抹除」（物理删行 + 抹 token），需要给接口加一个 `DeleteAccount(ctx, id)`（SQLite 实现 + 分布式阶段的 Postgres 实现照抄）。
**默认退场一律用状态，不做物理删除** —— 记录留着才能复盘「什么时候死的、死在哪个出口上」。

---

## 7. 网关对外

### 7.1 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/v1/images/generations` | OpenAI 兼容生图（`model`/`prompt`/`n`/`size`） |
| GET | `/v1/usage` | 按 token 查用量（次数 / 当天 / 7 天 / 30 天） |
| GET | `/healthz` | 账号池状态：各状态计数、可用号数、总额度分布 |
| — | `/` (控制台) | 内嵌静态页，见 §10 |

### 7.2 行为

| 项 | 决定 |
|---|---|
| 返回 | 默认 `b64_json`；请求带 `mode=url`（或配置开启）时落盘返 URL（目录 `data/images/`，表里存路径） |
| 多图 | `n>1` → 拆 n 个单请求 → 分发 n 个号 → 聚合 |
| 鉴权 | Bearer 访问令牌；令牌不对 → **401** |
| 限流 | 令牌桶，按 token id 计桶；超限 → **429** + `Retry-After` |
| 白名单 | 来源 IP；不在 → **403** |
| 池空 | **直接 503** + `Retry-After`，不排队 |
| 参数错 | **400** |

### 7.3 对外错误码表

| 情况 | 对外码 | 内部类别 | 账号动作 |
|---|---|---|---|
| 策略拒绝（正文文案） | 400 | `ErrContentPolicy` | **不动账号**（换号是错的） |
| 额度用完（正文文案） | 429 | `ErrQuotaExhausted` | → `quota_exhausted`，记 `reset_at` |
| 上游 429 | 429 | `ErrRateLimited` | → `cooldown`，记 `retry_after` |
| 上游 401 | 502 | `ErrUnauthorized` | → `need_refresh`，后台续期 |
| 上游 403 | 502 | `ErrForbidden` | → `suspect` +1，超阈值 → `banned` |
| 上游 5xx / 网络错 | 502 | transient | 换号，状态不变 |
| 令牌不对 | 401 | — | — |
| 白名单不过 | 403 | — | — |
| 限流超限 | 429 | — | — |
| 池空 | 503 | — | — |
| 请求不合法 | 400 | — | — |

⚠️ **额度识别必须排在策略识别之前** —— 上游「额度用完」和「策略拒绝」都是 **HTTP 200 + 普通 assistant 消息**，靠文案区分。magpie 踩过：泛化短语（「不能生成」）会把额度耗尽误判成策略拒绝。

---

## 8. 后台 worker（自动续航）

```
serve:
  打开 SQLite → 装配 Scheduler / gateway.Server / token.Service / usage.Store
    ├─ worker 1  额度巡检    pool.QuotaChecker     每 N 分钟刷 image_gen 额度（不消耗次数）
    ├─ worker 2  续期        authrefresh.RefreshWorker  need_refresh → 续期成功回池 / 失败标 dead
    └─ worker 3  到期回池    pool.ExpiryScanner    额度到期、冷却到期 → 自动回 fresh
```

> worker 3 **不打上游**（纯本地状态扫描），它是状态机的一部分 —— `quota_exhausted` 的号总得有人把它放回池子。
> 用户未单独勾选它，但缺了它额度到期后号就永远出不来，故随 v1 一起做。

**续航链路**：请求遇 401 → 号转 `need_refresh` → worker 2 续期成功转 `fresh` → 回池可用。
额度用尽 → 转 `quota_exhausted`（记 `reset_at`）→ worker 1 刷到新额度 / worker 3 到期回池。

**额度不写死**：free 套餐实测 5~25 张/天（不是一个定值），一律按 `conversation/init` 读到的 `remaining` / `reset_after` 算。

---

## 9. 参考图上传（v1 不做，方案已探明）

**上游不是 multipart，是三步**：

| 步 | 端点 | 内容 |
|---|---|---|
| 1 | `POST /backend-api/files` | JSON：`file_name` / `file_size` / `use_case:"multimodal"` / `mime_type` / `store_in_library` / `library_persistence_mode` / `width` / `height` → `{file_id, upload_url}` |
| 2 | `PUT upload_url` | **裸字节**；头 `X-Ms-Blob-Type: BlockBlob`、`X-Ms-Version: 2020-04-08`、`Content-Type: image/png`、`Origin/Referer: https://chatgpt.com` |
| 3 | `POST /backend-api/files/{file_id}/uploaded` | body `{}` |

**引用**：用户消息 `content_type:"multimodal_text"`，parts = `{"content_type":"image_asset_pointer","asset_pointer":"file-service://{file_id}","width":…,"height":…,"size_bytes":…}` + 文本（**图片在前，提示词在后**）；另带 `metadata.attachments[]`。

**两个硬约束**：

1. `prepare` 请求体要带 `attachment_mime_types`（排序去重）和 `prepare_image_upload_ids`，后者**最多 2 个**，≥3 直接 **422** ⇒ **一次最多 2 张参考图**。
2. 步 2 是单次 `Put Blob`（非分块），**必须先知道 `file_size`** ⇒ 步 1 的 JSON 里就要填长度。

**pipe 方案（省 VPS 内存）**：

```
客户端 multipart → 网关落临时文件（拿到长度）→ 步1 声明长度 → 步2 从文件流式 PUT → 删临时文件
```

内存占用与图片大小无关；代价是磁盘 IO + 上传失败不能原地重试（字节已流走，需要重传文件）。

**没有编辑专用模型**：改图和生图都是 `system_hints:["picture_v2"]` + `model:"auto"`（`gpt-image-2` 在上游就是 `auto`），区别只在用户消息带不带 `image_asset_pointer`。

**多图 × 参考图的未决点**：拆成 n 个子请求后，参考图要传 n 次。`file_id` 能否跨请求复用（`prepare_image_upload_ids` 暗示它是 prepare 级的）**未实测**。保守设计：一次请求内上传一次；n 图场景上传 n 次。

**参考实现**：`new_aurora/internal/chatgpt/files.go`（三步上传）+ `sse.go`（`GeneratePictureConversationImagesWithReferences`）；
最权威的抓包记录：`_research/chatgpt2api/docs/upstream-capture-2026-11-16.md`（§image-edit 段）。

---

## 10. 控制台（最小版）

**形态**：Go `embed` 把静态页打进二进制，JSON API 驱动，**无前端构建、无 npm**。管理接口用访问令牌鉴权。

**页面**：

| 页面 | 内容 |
|---|---|
| 账号池 | 表格：邮箱 / 状态（可用·冷却·额度用尽·待续期·隔离·封禁·死）/ 剩余额度 / 重置时间 / 出口 IP / 指纹模板 / 最近错误 |
| 账号操作 | 禁用 / **解禁（先 refresh 探针验证 + 可换出口，再回池）** / 抹除（删行 + 抹 token）/ 重新导入换 token |
| 容量 | 总生图容量（各账号 `remaining` 之和）、当天 / 7 天 / 30 天生图量 || 加账号 | 表单：邮箱 / 密码 / TOTP / 出口身份 → 后台跑登录流程 → 异步回填结果 |
| API Key | 创建（明文只显示一次）/ 列表 / 吊销 / 用量 |
| 健康 | 各状态计数、可用号数、worker 最近一轮结果 |

**加账号是长耗时**（登录 ~10~20s + MFA）⇒ 提交后立刻返回任务 id，页面轮询状态，不能同步阻塞 HTTP 请求。

---

## 11. 配置

`config/gateway.yaml` + 环境变量覆盖（`${ENV}` 引用敏感项）：

```yaml
server:   { port: 8080, public_base: "" }
storage:  { sqlite: "./data/gptimg2.db", images_dir: "./data/images" }
accounts: { list: "./data/accounts.txt", format: "auto" }   # auto | sep | jsonl
proxy:
  sources:                       # 有序列表：ipv6 优先，resin 备用
    - type: ipv6
      url: "http://127.0.0.1:33300"
      token: "${V6_TOKEN}"
    - type: resin
      url: "http://127.0.0.1:33300"
      platform: "US"
      token: "${RESIN_TOKEN}"
    - type: file
      path: "./data/proxies.txt"        # 只读候选池
limits:  { rate: 2, burst: 5 }                # 令牌桶：每秒补充 / 桶容量
whitelist: { mode: "off", cidrs: [] }
quota:   { check_interval: "120m", refresh_interval: "30m" }
pool:    { concurrency: 10, resident_ratio: 3 } # 常驻 = 并发 × ratio
```

敏感项（代理口令、网关 token、管理密钥）只走环境变量，**不落配置文件、不进日志、不进错误文本**。

---

## 12. 测试策略

- **全离线**：`httptest` 假服务器，任何测试不许打 `chatgpt.com`。
- **搬过来的包原样跑既有测试**（≈43k 行里含大量测试），这是搬运正确性的主要保证。
- 新写部分的覆盖点：清单解析（两种格式）· 入场流程（假 auth 服务）· 装配层 · HTTP 路由与错误码表 · usage 查询 · 控制台 API · 配置解析 · **队列库的并发语义**（FIFO 公平、谓词取不丢件、关闭唤醒等待者、有界满时拒绝、并发 Push/Pop 无竞态）。
- **凭据卫生**：测试只用占位值（`test-access-token`）；错误文本里不回显 token / cookie / 邮箱。

---

## 13. 风险与未实测项

| # | 风险 | 缓解 |
|---|---|---|
| R1 | **纯协议注册出来的号寿命 13 分钟 ~ 6 小时**（风控回溯停用） | 池子里以**存量可用号**为主，注册只是补充；控制台要能一眼看出号的状态与存活时间 |
| R2 | **一号一出口的货源还没到手**（resin / IPv6 段） | 代理库先做扎实，配置留好；没货源时用代理池文件顶 |
| R3 | **一个出口承载多个号生图会不会被关联** —— 未实测 | 控制台记录每号的出口；先小规模验证 |
| R4 | `file_id` 跨请求复用未实测 | 保守：一次请求上传一次 |
| R5 | `internal/so` 的 VM 未解（`so: vm unresolved`） | auth 域可跳过 so；chat 域实测能过（2026-12-01 实测通过） |
| R6 | **真实账号端到端验收从未做过**（gptrgtry 的 `P2-7` 至今是 human 卡） | v1 验收必须真跑一次：登录 → 导入 → 生图 → 下载 PNG |

---

## 14. 明确不做（v1）

分布式控制面 · 改图 / 图生图 · 可观测性指标 · 手机短信 · 账号健康探针 worker · IPv6 代理服务端 · 账号注册之外的任何上游逆向扩展 · **把 `internal/queue` 接进账号池**（库先落地，接入另议）· **代理池文件写回**（只读）· **代理库存表 `proxy_entries`**（不建，绑定关系从账号表反查）
