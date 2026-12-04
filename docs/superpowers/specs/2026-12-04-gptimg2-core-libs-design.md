# gptimg2 核心库设计 —— 队列 / worker / 账号池 / 代理池

> **这份文档只管我们加的东西。**
> 登录、注册、浏览器指纹、HTTP client、生图协议逆向、SQLite、令牌桶、访问令牌、用量 —— 那些是**地基**，从 gptrgtry 搬过来改 import 路径即可，本文档不重复设计。
> **账号池、代理池、队列、worker 整套流程闭环 —— 是我们自己的设计，本文档逐个函数定死。**

> 状态：**设计稿，待用户逐项审核**。
> 日期：2026-12-04
> 上游规格：`docs/superpowers/specs/2026-12-03-gptimg2-v1-design.md`

---

## §0 边界：搬什么、我们做什么

### 0.1 三层划分

| 层 | 内容 | 来源 | 动 |
|---|---|---|---|
| **L0 基础设施** | `auth` 登录 · `register` 注册 · `browserfp` 指纹模板 · `httpclient` HTTP client（含 uTLS）· `imgapi` 生图协议逆向 · `util` 工具 · `token` 访问令牌 · `usage` 用量 · `limiter` 令牌桶 | **搬 gptrgtry** | 只改 import 路径，逻辑一行不改 |
| **L1 我们加的** | `identity` 身份档案 · `queue` 通用队列 · `worker` worker 闭环框架 · `accountpool` 账号池 · `proxy` 代理池 · `imagesize` 图片头解析 · `refimage` 参考图 · `imgjob` 生图编排 · `imgurl` 下载 URL 签名 | **新写** | 本文档 §2–§5 逐个函数定死 |
| **L2 编排** | `gateway` 网关层 · `app` 装配层 · `web` 控制台 | `gateway` 搬（改依赖指向 L1）；`app`/`web` 新写 | 见 §6 |

### 0.2 ⚠️ 一条硬决定：**gptrgtry 的 `internal/pool` 不搬**

gptrgtry 的 `internal/pool` 是「**每次取号查 DB + DB 租约**」的模型，与我们的**内存热池**在根上冲突：它的 `Scheduler`/`Loader`/`Lease`/`ClaimForMaintenance` 整套租约原语在我们的模型里没有对应物。

⇒ **我们自己写**模型、状态机、存储接口、SQLite 实现（本文档 §4）。

**但保留与 gptrgtry `pool` 同名的类型**，让搬过来的 `gateway`（4000+ 行测试）只需改 import 路径就能跑：

| gptrgtry `pool` | 我们的 `accountpool` | 差异 |
|---|---|---|
| `Account` | `Account` | **字段不同** —— 我们多三个 token 过期时刻（§4.2） |
| `Status`（9 个值） | `Status` | ⚠️ **值域逐字相同**（刻意保留，§4.2）—— 这样搬过来的 gateway 里那些 `pool.StatusFresh` 字面量不用改 |
| `Trigger`（13 个值） | `Trigger` | ⚠️ **值域逐字相同**（§4.2） |
| `Params` / `Transition` | `Params` / `Transition` | 字段**几乎相同**；我们给 `Params` 加了 `QuotaRemaining`（§4.2） |
| `Lease{Account, Token, ExpiresAt}` | `Lease{Account Snapshot, Client}` | ⚠️ **没有租约 Token / ExpiresAt**（我们没有 DB 租约）；`Account` 是 `Snapshot` 不是 `Account`（§4.5.2） |
| `Store`（27 个方法，含租约那套） | `Store`（**只有我们用得上的那些**） | 见 §4.4 |
| `Scheduler` / `Loader` / `ExpiryScanner` / `RefreshWorker` / `QuotaChecker` | **不搬** | 被 `accountpool` + `worker` 取代 |
| `errmap.Map` | `accountpool.Classify` | 我们自己定义分类规则（§4.6） |
| `pool.Account.Step`（纯函数状态机） | `accountpool.Account.Step` | ⚠️ **语义逐字一致，我们重新实现一遍** —— 这样搬过来的 gateway 只需改 import 路径（§4.3） |

⚠️ **名字一样不等于类型一样** —— `Lease.Account` 的**类型变了**（`Account` → `Snapshot`），
`Store` 的方法**少了一大半**。搬过来的 gateway 里**只用到** `lease.Account`、
`pool.Trigger*`、`pool.Params`、`pool.Status*` ⇒ 触发器/状态/参数那部分**纯改名**；
但 `lease.Account.X` 的**字段名要逐个核**（§6.2 给了核对清单）。

### 0.3 我们加的九个库，一句话各是什么

| 库 | 一句话 | 依赖谁 |
|---|---|---|
| `internal/identity` | **一号一 IP 一 指纹一 profile** 的代码化：身份档案 + 三个客户端工厂 | `browserfp` `httpclient` `auth` `imgapi`（L0） |
| `internal/queue` | 一个**不认业务**的 FIFO 队列库 | 无 |
| `internal/worker` | 一个**不认业务**的「投递 → 消费 → 巡检 → 看门狗」闭环框架 | 无 |
| `internal/accountpool` | 账号池：模型 + 状态机 + 存储 + 内存热池 + 三类 worker 的业务处理 | `queue` `worker` `identity` |
| `internal/proxy` | 代理池：来源 → 分配（两层） | 无业务依赖（只用标准库 + `util` 的脱敏） |
| `internal/imagesize` | **只读图片文件头**解析出宽高与类型（零依赖、内存与图大小无关） | 无 |
| `internal/refimage` | 参考图：校验 → 落临时文件 → 调上游三步 → 记账 → 清理 | `imagesize` `imgapi`（L0） |
| `internal/imgjob` | 生图编排：校验参数 → 拆 n 个子请求 → **先取 n 个号** → 并行 → 聚合 | `accountpool` `refimage` `imagesize` |
| `internal/imgurl` | **我们自己的**图片下载 URL：HMAC 签发 + 校验（零依赖） | 无 |

⚠️ **后四个库（`imagesize` / `refimage` / `imgjob` / `imgurl`）是 2026-12-04 追加的** ——
它们支撑「参考图上传 + 返回可下载的 URL」这条链路（§4.12 ~ §4.14）。
⚠️ **`imgurl` 的存在是被上游逼出来的**：上游资产 URL **需要 Bearer 鉴权**（§4.14.1），
所以「把上游 URL 直接返给调用方」不成立 —— 我们必须自己签一个 URL。

---

## §1 库的图谱

### 1.1 静态依赖图（箭头 = 「依赖」）

```
                          ┌──────────────────────────────────────────┐
                          │  L2 编排                                 │
                          │  cmd/gptimg2 · internal/app · internal/web│
                          └───────────────┬──────────────────────────┘
                                          │
              ┌───────────────────────────┼───────────────────────────┐
              ▼                           ▼                           ▼
      ┌───────────────┐           ┌───────────────┐           ┌───────────────┐
      │  gateway      │           │  app          │           │  web          │
      │  （搬，改依赖）│          │  （新写）      │           │  （新写）      │
      └───────┬───────┘           └───────┬───────┘           └───────┬───────┘
              │                           │                           │
              │                           │                           │
              ▼                           ▼                           ▼
      ┌───────────────────────────────────────────────────────────────┐
      │  L1 我们加的                                                  │
      │                                                               │
      │   ┌────────────┐        ┌────────────┐                        │
      │   │accountpool │───────▶│  worker    │  （投递/消费/巡检/看门狗）│
      │   └─────┬──────┘        └────────────┘                        │
      │         │  用它的 FIFO 队列                                   │
      │         ▼                                                    │
      │   ┌────────────┐                                              │
      │   │   queue    │                                              │
      │   └────────────┘                                              │
      │                                                               │
      │   ┌────────────┐                                              │
      │   │  identity  │  （一号一 IP 一 指纹一 profile）             │
      │   └─────┬──────┘                                              │
      │         │ 造客户端                                            │
      │   ┌─────┴──────┐        ┌────────────┐                        │
      │   │   proxy    │        │            │                        │
      │   └────────────┘        │ accountpool│ ◀── 边界在 accountpool│
      │                          └────────────┘                       │
      │                                                               │
      │   ┌────────────┐   ┌────────────┐   ┌────────────┐            │
      │   │   imgjob   │──▶│  refimage  │──▶│  imagesize │            │
      │   │拆n/并行/聚合│   │校验/落盘/上传│   │只读文件头 │            │
      │   └─────┬──────┘   └────────────┘   └────────────┘            │
      │         │                                                     │
      │   ┌─────┴──────┐                                              │
      │   │   imgurl   │  （签发我们自己的下载 URL）                  │
      │   └────────────┘                                              │
      └───────────────────────────────────────────────────────────────┘
              │                    │                    │
              ▼                    ▼                    ▼
      ┌───────────────────────────────────────────────────────────────┐
      │  L0 基础设施（搬）                                             │
      │  imgapi · auth · register · browserfp · httpclient · util     │
      │  token · usage · limiter                                       │
      └───────────────────────────────────────────────────────────────┘
```

**六条依赖铁律：**

1. **`queue` 不依赖任何东西**（连 `util` 都不依赖）⇒ 换掉它只需要重写这一个包。
2. **`worker` 不依赖任何业务包** ⇒ 它是**机制**，账号池是**业务**。worker 不知道「账号」是什么。
3. **`identity` 不依赖 `accountpool`** ⇒ 身份档案只认「账号行里的哪几个字段」（`identity.Row`），
   账号行怎么存是 `accountpool` 的事。**反依赖会成环。**
4. **`accountpool` 不依赖 `gateway`** ⇒ 依赖方向永远是 `L2 → L1 → L0`，没有反向边、没有环。
5. **`imagesize` 与 `imgurl` 零依赖**（只用标准库）⇒ 它们是**纯计算**，不碰网络、不碰数据库、
   不碰任何业务包 ⇒ 单测不需要任何桩。
6. **`refimage` 不依赖 `accountpool`** ⇒ 它只认「一个账号 id + 一个造好的客户端」，
   不认账号池的类型 ⇒ 换池子不影响参考图链路。

⚠️ **`accountpool` 与 `gateway` 的接口边界**：`gateway` 需要「取号 / 归还」两个能力。我们**在 `accountpool` 里定义这个接口**（`accountpool.Pooler`），`gateway` 依赖它 —— 而不是反过来。这样 `gateway` 换成别的池子实现也不影响 `accountpool`。

### 1.2 运行时的库应用关系（一次生图请求穿过哪些库）

```
客户端
  │  POST /v1/images/generations  或  /v1/images/edits
  ▼
┌────────────────────────────────────────────────────────────────────┐
│gateway.Server                                                 (L2) |
│ ① 鉴权      → token.Service                   (L0)                 │
│ ② 白名单    → gateway.Whitelist                                    │
│ ③ 限流      → limiter.Limiter                  (L0)                 │
│ ④ 解析请求  → 按 Content-Type 分派：JSON / multipart               │
│ ⑤ 校验参数  → imgjob.Validate                   (L1)               │
│ ⑥ 参考图落地 → refimage.Save → data/uploads/<request_id>/  (L1)    │
│      └─ imagesize.Probe  只读文件头拿宽高             (L1)         │
│ ⑦ 先取 n 个号 → accountpool.Pool.AcquireN       (L1)  ──┐          │
│      取不到 ⇒ 503（一个上游调用都没发生）             │            │
│ ⑧ 拆 n 个子请求 → n 个 goroutine 并行：                      │        │
│   ⑨ 上传参考图 → refimage.Upload → imgapi 三步    (L1/L0)│         │
│   ⑩ 生图     → imgapi.Client.Generate            (L0)   │          │
│      └─ httpclient/bogdanfinn (带代理+uTLS)        (L0)   │          │
│   ⑪ 记账     → upstream_files + usage_records    (L1/L0) │         │
│   ⑫ 删会话 + 删上传的参考图 → 上游 DELETE         (L0)    │        │
│   ⑬ 归还     → accountpool.Pool.Release           (L1)  ──┘        │
│ ⑭ 聚合 n 个结果 → url 模式：imgurl.Signer 签我们自己的 URL (L1)    │
│ ⑮ 记用量    → usage.Store                        (L0)              │
└────────────────────────────────────────────────────────────────────┘
                    │
                    │ ⑦⑬ 触发的状态变更
                    ▼
      ┌─────────────────────────────────────────────┐
      │ accountpool 的三类 worker handler   (L1)   │
      │   续期 handler → authrefresh → auth (L0)   │
      │   退场 handler → imgquota  → imgapi  (L0)   │
      │   巡查 handler → 只查库，不打上游            │
      └─────────────────────────────────────────────┘
                    │
                    ▼
      ┌─────────────────────────────────────────────┐
      │ worker 框架：投递 → 消费 → 巡检 → 看门狗 (L1)│
      └─────────────────────────────────────────────┘
                    │
                    ▼
      ┌─────────────────────────────────────────────┐
      │ accountpool.Store → SQLite              (L0)│
      └─────────────────────────────────────────────┘
```

### 1.3 一次 401 的完整时序（这套设计的核心闭环）

```
请求线程                内存队列         续期 worker        SQLite        上游
   │                      │                 │                │            │
   │─ Acquire() ──────────▶│ 出队            │                │            │
   │◀─ Lease{Account} ─────│                 │                │            │
   │                      │                 │                │            │
   │─ Generate() ─────────────────────────────────────────────▶│ 401       │
   │◀─ ErrUnauthorized ──────────────────────────────────────────│            │
   │                      │                 │                │            │
   │─ Release(401) ───────▶│ 丢弃快照        │                │            │
   │  └─ 投递 job ───────────────────────────▶│                │            │
   │  （不等！）                             │─ 重读 DB ────▶│            │
   │                      │                 │◀─ need_refresh │            │
   │                      │                 │─ SetStatus(need_refresh) ─▶│
   │                      │                 │                │            │
   │─ 返回 502 给客户端 ──▶│                 │─ refresh ─────────────────▶│
   │  （不等续期完成）       │                 │◀─ 新 access + 新 refresh + expires_in
   │                      │                 │                │            │
   │                      │                 │─ 一个事务 ───▶│            │
   │                      │                 │  SetTokens     │            │
   │                      │                 │  SetTokenExpiry│            │
   │                      │                 │  SetStatus=fresh            │
   │                      │◀─ 推回新快照 ────│                │            │
   │                      │                 │                │            │
```

⚠️ **三处顺序是硬的**：
1. **投递不等** —— 请求线程不因续期阻塞（§3.4）。
2. **先落库、后推回队列** —— refresh 会轮换 refresh token，旧值立刻失效。崩在中间 ⇒ 这个号救不回来（§4.6.1）。
3. **先落 `need_refresh`、再调上游** —— 上游调用途中崩了，这个号在库里是「待续期」，巡查会捡起来（§4.6.1）。

---
## §2 通用队列库 `internal/queue`

> **定位**：一个**不认业务**的、带容量上限的 FIFO 队列。账号池、代理池、任何任务队列都能用。
> **依赖**：无。**不 import 任何东西**（连 `util` 都不 import）。
> 对应规格 §6.6（那里是简版，这里是完整签名）。

### 2.1 导出 API 全清单

```go
package queue

// ── 错误 ──

// ErrClosed 是队列已关闭时的错误。Close() 之后 PopWait 返回它。
var ErrClosed = errors.New("队列已关闭")

// ── 队列本体 ──

// Queue 是一个带容量上限的 FIFO 队列。
//
// 并发安全：内部一把 mutex 保护全部状态。
// 实现用 mutex + sync.Cond（不是 channel）—— 有界 + 谓词取 + 关闭这三件事用 channel 很难写干净。
type Queue[T any] struct {
    // ...（内部字段不导出）
}

// New 构造一个队列。
// 入参：cap —— 容量上限；<= 0 表示**无界**（不限制长度，只受内存限制）。
// 出参：*Queue —— 空队列，可以直接 Push。
func New[T any](cap int) *Queue[T]

// Push 入队一个元素。
// 入参：item —— 要入队的元素（值语义，队列持有它的一份拷贝）。
// 出参：bool —— true = 入队成功；false = **队列已满，元素被丢弃**（不阻塞、不等待）。
// ⚠️ 有界队列满了**必须返回 false 而不是阻塞** —— 投递方是请求线程，不能被拖住。
func (q *Queue[T]) Push(item T) bool

// Pop 非阻塞出队。
// 入参：无。
// 出参：(T, bool) —— 元素与是否取到；队列空则返回零值 + false。
func (q *Queue[T]) Pop() (T, bool)

// PopWait 阻塞出队，直到取到元素 / ctx 取消 / 队列关闭。
// 入参：ctx —— 取消信号；被取消时返回 ctx.Err()。
// 出参：(T, error) —— 元素与错误；队列已关闭返回 ErrClosed。
func (q *Queue[T]) PopWait(ctx context.Context) (T, error)

// PopIf 按谓词出队。
// 入参：ctx —— 取消信号；pred —— 谓词，命中即返回。
// 出参：(T, error) —— 命中的元素与错误。
// ⚠️ **不满足谓词的元素不会被丢掉**：它们进 pending 暂存，取到目标后**按原序放回队头**。
//    （跳过一个 token 过期的号不能把队列顺序搅乱。）
func (q *Queue[T]) PopIf(ctx context.Context, pred func(T) bool) (T, error)

// RemoveIf 按谓词摘除元素。
// 入参：pred —— 谓词。
// 出参：int —— 摘掉的数量。
// ⚠️ 这个是**通用**版；「按账号 id 摘除」由调用方写谓词（accountpool 提供 RemoveAccount 包装）。
func (q *Queue[T]) RemoveIf(pred func(T) bool) int

// UpdateIf 按谓词**原地**更新元素。
// 入参：pred —— 谓词；fn —— 修改函数（就地改字段）。
// 出参：int —— 更新了几条。
//
// ⚠️ **为什么需要它**：续期成功后要更新队列里那条快照的 token 与过期时刻，
//    但**不能改变它在队列里的位置**（先摘再推 = 插队，破坏 FIFO）。
func (q *Queue[T]) UpdateIf(pred func(T) bool, fn func(*T)) int

// Len 当前**可取元素总数**（含 pending 暂存）。
// 出参：int。
func (q *Queue[T]) Len() int

// Cap 容量上限；<= 0 表示无界。
func (q *Queue[T]) Cap() int

// Stats 队列统计快照。
func (q *Queue[T]) Stats() Stats

// Close 关闭队列。
// 入参：无。
// 出参：error —— 重复关闭返回 ErrClosed；首次关闭返回 nil。
// 语义：Close 之后 PopWait 立即返回 ErrClosed，Push 返回 false。
// ⚠️ **唤醒全部等待者** —— 否则停机时一堆 goroutine 永久挂着。
func (q *Queue[T]) Close() error

// ── 统计 ──

// Stats 是队列的运行期计数。
type Stats struct {
    Len      int   // 当前元素数（含 pending）
    Pending  int   // pending 暂存里的元素数
    Cap      int   // 容量上限（<=0 = 无界）
    Pushed   int64 // 累计入队成功
    Popped   int64 // 累计出队成功
    Dropped  int64 // 累计因队列满被丢弃（Push 返回 false 的次数）
    Rejected int64 // 累计因队列已关闭被拒
}
```

### 2.2 语义细节

| 语义 | 决定 | 为什么 |
|---|---|---|
| 公平性 | **严格 FIFO**，先来先到 | 不给号的人插队会饿死 |
| 谓词取不丢件 | 不满足的元素进 `pending` 暂存，取到目标后**按原序放回队头** | 跳过一个 token 过期的号不能把队列顺序搅乱 |
| 关闭语义 | `Close()` 后 `PopWait` 返回 `ErrClosed`；`Push` 返回 `false` | 服务停机时不能有一堆请求永久挂着 |
| 满时行为 | `Push` **立即返回 false**，不阻塞 | 投递方是请求线程；阻塞 = 把上游的慢传导成网关的慢 |
| 满时是否计数 | 是，`Stats.Dropped++` | 丢弃必须是**可观测**的，否则账号会静默消失 |
| 实现 | `mutex + sync.Cond` | 有界 + 谓词 + 关闭三件事用 channel 很难写干净 |
| 泛型 | `Queue[T any]`，**不绑账号** | 账号池、代理池、任务队列都能用 |

⚠️ **ctx 取消怎么实现**：`sync.Cond` 没法 select。做法是**每次阻塞等待前起一个 watcher goroutine**：

```go
// 在 Wait 之前
done := make(chan struct{})
defer close(done)
go func() {
    select {
    case <-ctx.Done():
        q.cond.Broadcast()      // 唤醒 Wait，让它自己检查 ctx.Err()
    case <-done:
    }
}()
q.cond.Wait()
// Wait 返回后检查 ctx.Err() / q.closed
```

代价：每次阻塞等待多一个 goroutine。v1 的消费者数量是 **1~3 个**（续期通道 1，退场通道 2）⇒ 完全可接受。

⚠️ **`PopWait` 在 v1 里唯一的调用方是 worker 消费者**（业务侧取号走 `Pop` 非阻塞，取不到就 503）。

⚠️ **`RemoveByID` 为什么不留在泛型队列里**：`Queue[T]` 的 `T` 没有 `ID` 字段，Go 的泛型没法在方法里凭空取 id ⇒ 泛型队列只能给 `RemoveIf(pred)`。**「按 id 摘除」由 `accountpool.Pool.RemoveAccount(id)` 包装**，它自己写谓词：

```go
func (p *Pool) RemoveAccount(id int64) bool {
    return p.queue.RemoveIf(func(s Snapshot) bool { return s.ID == id }) > 0
}
```

### 2.3 使用示例

```go
q := queue.New[accountpool.Snapshot](cap)     // cap = 并发 × 3

// 补货器：批量入队，满了就停（返回 false = 满了）
for _, s := range snapshots {
    if !q.Push(s) {
        break                                     // 满了，剩下的等下一轮
    }
}

// 请求线程：取号（永不阻塞）
if s, ok := q.Pop(); ok {
    return s, nil
}
return ErrNoAvailableAccount                    // 503

// worker 消费者：阻塞取
s, err := q.PopWait(ctx)
switch {
case errors.Is(err, queue.ErrClosed): return nil   // 停机
case err != nil: return err                        // ctx 取消
}
```

---

## §3 worker 闭环框架 `internal/worker`

> **定位**：一个**不认业务**的「投递 → 消费 → 巡检 → 看门狗」框架。
> **它不知道「账号」是什么** —— 它只知道「任务」和「处理器」。
> **依赖**：无。`queue` 通过**接口**接进来（`Source` / `Sink`），worker 不 import queue。
> 对应规格 §6.5（worker 通道）、§6.5.6（卡死对策）、§6.5.7（定期巡查）。

### 3.1 组件拆解

```
┌──────────────────────────────────────────────────────────────┐
│  worker.Runner[T]                                            │
│                                                              │
│   supervisor goroutine  ── 心跳检查 / 卡死判定 / 就地重启      │
│        │                                                     │
│        ├── consumer goroutine × N ── PopWait → Handler(ctx)   │
│        │        （单次处理带 ctx 超时；panic 被 recover）       │
│        │                                                     │
│        └── inspector goroutine  ── 每 InspectInterval 调一次    │
│                 Inspect(ctx)                                  │
│                                                              │
│   worker.Dispatcher[T] ── 只投递，不等（满了丢弃 + 计数）        │
└──────────────────────────────────────────────────────────────┘
```

### 3.2 导出 API 全清单

```go
package worker

// ── 接口：解耦 queue ──

// Sink 是 worker 投递任务的目标。
// 入参实现方：*queue.Queue[T]（Push 满了返回 false）。
type Sink[T any] interface {
    // Push 投递一个任务；返回 false 表示目标已满、任务被丢弃。
    Push(item T) bool
}

// Source 是 worker 取任务的地方。
// 入参实现方：*queue.Queue[T]。
type Source[T any] interface {
    // PopWait 阻塞取一个任务；ctx 取消或目标关闭时返回错误。
    PopWait(ctx context.Context) (T, error)
    // Len 当前积压量。
    Len() int
}

// ── 处理器 ──

// Handler 处理一个任务。
// 入参：ctx —— **已经带好超时**的上下文（超时时长 = Config.HandlerTimeout）；
//       item —— 任务载荷。
// 出参：error —— nil = 处理成功；非 nil = 处理失败（按 Config.MaxAttempts 决定是否重试）。
type Handler[T any] func(ctx context.Context, item T) error

// HandleFunc 把普通函数适配成 Handler（省得每次都写闭包类型转换）。
func HandleFunc[T any](f func(ctx context.Context, item T) error) Handler[T]

// ── 投递器 ──

// Dispatcher 是 worker 侧的投递器：**只投递，不等待**。
//
// ⚠️ 它存在的唯一理由是把「满了怎么办」这条规则**收在一处**：
//    满了 → 丢弃 + 计数 + 调 OnDrop（打日志/告警），**绝不阻塞调用方**。
type Dispatcher[T any] struct { /* ... */ }

// NewDispatcher 构造投递器。
// 入参：sink —— 投递目标；name —— 通道名（用于日志与统计）；onDrop —— 丢弃回调（可为 nil）。
// 出参：*Dispatcher[T]。
func NewDispatcher[T any](sink Sink[T], name string, onDrop func(item T)) *Dispatcher[T]

// Dispatch 投递一个任务。
// 入参：item。
// 出参：bool —— true = 投递成功；false = 目标已满、任务被丢弃。
func (d *Dispatcher[T]) Dispatch(item T) bool

// Dropped 累计丢弃数。
func (d *Dispatcher[T]) Dropped() int64

// Name 通道名。
func (d *Dispatcher[T]) Name() string

// ── 配置 ──

// Config 是一组 worker 的配置。
type Config[T any] struct {
    // Name 是 worker 名（日志前缀、控制台展示）。
    Name string

    // Source 任务来源。
    Source Source[T]

    // Handler 任务处理器。
    Handler Handler[T]

    // Concurrency 消费者并发数。默认 1。
    // ⚠️ **续期通道必须固定为 1** —— refresh token 每次用都轮换，
    //    两个消费者同时 refresh 同一个号 ⇒ 一个成功一个 400 ⇒ 好的那个被误判成 dead。
    Concurrency int

    // HandlerTimeout 单次处理的 ctx 超时。默认 30s。
    // ⚠️ 这是「单个任务卡不住循环」的第一道防线。
    HandlerTimeout time.Duration

    // MaxAttempts 单个任务最多尝试几次。默认 1（不重试）。
    MaxAttempts int

    // RetryBackoff 重试间隔。默认 1s。
    RetryBackoff time.Duration

    // InspectInterval 巡检周期。默认 5s；<= 0 表示不启用巡检。
    InspectInterval time.Duration

    // Inspect 巡检函数。
    // 入参：ctx —— 带超时的上下文。
    // 出参：(int, error) —— 本轮处理条数与错误。
    Inspect func(ctx context.Context) (int, error)

    // WatchdogInterval 看门狗检查周期。默认 10s。
    WatchdogInterval time.Duration

    // WatchdogTimeout 心跳超时阈值。默认 60s。
    WatchdogTimeout time.Duration

    // WatchdogRestartLimit 连续重启失败上限。默认 3。
    // 超过 ⇒ 调 OnFatal（默认 os.Exit(1)），交给 supervisor 拉起整个进程。
    WatchdogRestartLimit int

    // OnFatal 看门狗彻底失败时的回调。默认 os.Exit(1)。
    OnFatal func(reason string)

    // Logger 日志器。默认 slog.Default()。
    Logger *slog.Logger

    // Now 时钟。默认 time.Now（测试注入用）。
    Now func() time.Time
}

// ── 运行体 ──

// Runner 是一组 worker 的运行体。
type Runner[T any] struct { /* ... */ }

// New 构造 Runner 并做参数校验（补默认值）。
// 入参：cfg。
// 出参：(*Runner[T], error) —— 参数非法时返回错误。
func New[T any](cfg Config[T]) (*Runner[T], error)

// Start 启动（消费者 + 巡检 + 看门狗）。
// 入参：ctx —— 生命周期；被取消时所有 goroutine 退出。
// 出参：error —— 重复启动返回错误。
func (r *Runner[T]) Start(ctx context.Context) error

// Stop 停止并等待所有 goroutine 退出。
// 入参：ctx —— 等待超时；超时则强制返回（不杀 goroutine，靠进程退出兜底）。
// 出参：error。
func (r *Runner[T]) Stop(ctx context.Context) error

// Stats 运行期统计。
func (r *Runner[T]) Stats() Stats

// Alive 是否在运行。
func (r *Runner[T]) Alive() bool

// ── 统计 ──

// Stats 是 worker 的运行期计数。
type Stats struct {
    Name           string
    StartedAt      time.Time
    Processed      int64 // 成功处理的任务数
    Failed         int64 // 处理失败（耗尽重试）的任务数
    Retried        int64 // 重试过的次数
    Dropped        int64 // 队列满被丢弃的任务数
    Restarts       int64 // 看门狗触发的就地重启次数
    QueueLen       int   // 当前积压
    LastHeartbeat  time.Time
    LastError      string
    LastInspect    time.Time
}
```

### 3.3 关键逻辑细节

#### 3.3.1 心跳与「卡死」判定

⚠️ **朴素做法是错的**：让消费者每处理完一个任务写心跳 ⇒ **队列空、没人干活时心跳也会停** ⇒ 误判卡死。

⇒ **本设计**：心跳由 **消费者在每次进入 `PopWait` 之前**写一次（也就是「循环还在推进」）。
判定卡死的条件是**两个条件同时成立**：

```
now - lastHeartbeat > WatchdogTimeout   （循环不再推进）
   AND
(队列非空 OR 有任务正在处理)              （不是「没事干」，是真的卡住）
```

| 场景 | 心跳 | 队列/在处理 | 判定 |
|---|---|---|---|
| 空闲（队列空，没人要） | 旧 | 都空 | ✅ **不算卡死** |
| 消费者 goroutine 死了 | 旧 | 队列非空 | ❌ **卡死** ⇒ 重启 |
| 处理器卡住不返回 | 旧（进 PopWait 前写的） | 在处理 > 0 | ❌ **卡死** ⇒ 重启（但 ctx 超时会先兜住） |
| 正常消费 | 新 | — | ✅ |

⚠️ **ctx 超时是第一道防线，看门狗是第二道**：
`HandlerTimeout`(30s) < `WatchdogTimeout`(60s) ⇒ 处理器卡住时**先被 ctx 超时打断**，看门狗是兜底。

#### 3.3.2 就地重启怎么实现

```
supervisor goroutine:
  attempt = 0
  for {
      runCtx, cancelRun := context.WithCancel(supCtx)
      起 N 个 consumer + 1 个 inspector，都挂在 runCtx 上
      循环:
          每 WatchdogInterval 检查一次心跳
          卡死 ⇒ cancelRun() ⇒ 等 consumer 退出 ⇒ attempt++
                  attempt > WatchdogRestartLimit ⇒ OnFatal("worker 卡死，重启失败") ⇒ 退出
                  否则 ⇒ break 内层循环，重新起 consumer（= 就地重启）
          supCtx 取消 ⇒ cancelRun() ⇒ 等退出 ⇒ return
  }
```

⚠️ **重启会丢在途任务**：卡死时正在处理的那个任务已经从队列里出队了，重启后不会再被消费。
⇒ **兜底是巡检**：巡检从 DB 里重新捞出「需要续期 / 是孤儿」的账号重新投递（§4.6.3）。
⇒ **这不是遗漏，是刻意的分工**：队列保证「不重复」，DB 巡检保证「不丢」。

#### 3.3.3 panic 处理

⚠️ **panic 直接杀整个进程**（规格 §6.5.6 第一行）⇒ 消费者 goroutine 里**必须 recover**：

```go
defer func() {
    if p := recover(); p != nil {
        r.recordFailure(fmt.Sprintf("panic: %v", p))
        // 计数 + 记 lastError；循环继续
    }
}()
```

⚠️ 但**业务处理器的 panic 不该被静默吞掉** —— recover 之后要打 **Error 级**日志 + 计数，进控制台可见。

#### 3.3.4 重试

| 参数 | 含义 |
|---|---|
| `MaxAttempts` | 单任务最多尝试几次。默认 1 = 不重试 |
| `RetryBackoff` | 重试间隔。默认 1s，**固定间隔**（不指数退避 —— 任务量小，退避收益低） |

⚠️ **重试要重新读状态**：续期任务重试时，handler 内部会重新读 DB 再判断（§4.6.1）⇒ 重试是安全的、幂等的。

### 3.4 使用示例（一个完整的 worker 组）

```go
// ① 建两个通道
refreshQ := queue.New[accountpool.RefreshTask](1024)
retireQ  := queue.New[accountpool.RetireTask](1024)

// ② 建两个投递器
refreshDisp := worker.NewDispatcher(refreshQ, "refresh", func(t accountpool.RefreshTask) {
    log.Warn("续期通道满了，任务被丢弃", "id", t.ID)
})
retireDisp := worker.NewDispatcher(retireQ, "retire", nil)

// ③ 建两个 worker
refreshRunner, err := worker.New(worker.Config[accountpool.RefreshTask]{
    Name:           "refresh",
    Source:         refreshQ,
    Handler:        accountpool.NewRefreshHandler(...).Handle,
    Concurrency:    1,                    // ⚠️ 必须 1
    HandlerTimeout: 30 * time.Second,
    WatchdogTimeout: 60 * time.Second,
    WatchdogRestartLimit: 3,
})
retireRunner, err := worker.New(worker.Config[accountpool.RetireTask]{
    Name:           "retire",
    Source:         retireQ,
    Handler:        accountpool.NewRetireHandler(...).Handle,
    Concurrency:    2,
    HandlerTimeout: 10 * time.Second,
})

// ④ 起
refreshRunner.Start(ctx)
retireRunner.Start(ctx)

// ⑤ 用
refreshDisp.Dispatch(accountpool.RefreshTask{ID: id, Force: true})   // 满了就丢弃，不阻塞
```

---
## §4 我们加的核心域：账号池 · 身份档案 · 生图编排

> **定位**：§4.1–§4.10 是**账号池** `internal/accountpool`；§4.11 是**身份档案** `internal/identity`；
> **§4.12–§4.14 是生图编排**（`internal/imgjob` / `internal/refimage` + `internal/imagesize` / `internal/imgurl`）——
> 这三节是 2026-12-04 为「参考图 + n 张 + 返回可下载 URL」新增的。
> **依赖**：`queue`（队列）· `worker`（框架）· L0 的 `imgapi` / `auth` / `browserfp` / `util`。
> **不依赖** `gateway`（依赖方向永远是 L2 → L1 → L0）。
> 对应规格 §5（入场）、§6（账号池）、§7（网关对外）、§9（参考图）。

### 4.1 包内文件划分

```
internal/accountpool/
├── model.go        Account / Snapshot / Status / Trigger / Params / Transition
├── machine.go      Account.Step —— 纯函数状态机
├── store.go        Store 接口 + 错误定义
├── sqlite.go       SQLite 实现（DDL + 各方法）
├── pool.go         Pool —— 内存热池（取号 / 归还 / 补货器 / 启动复位）
├── client.go       per-account HTTP client 缓存
├── handler_state.go   StateHandler —— 状态通道（成功写回 / 403 / 429 / 额度 / 5xx）
├── handler_refresh.go RefreshHandler —— 续期通道
├── inspector.go    Inspector —— 巡检（清孤儿 / 找待续期 / 到期回池）
├── importer.go     Importer —— 清单入场（登录 + 落库）
└── types.go        RefreshTask / StateTask / ImportRecord / ...
```

### 4.2 模型

```go
package accountpool

// ── 状态 ──

// Status 是账号在池子里的状态。
//
// ⚠️ **值域与 gptrgtry 的 pool.Status 逐字相同** —— 这是刻意保留的：
//    搬过来的 gateway 里到处是 `pool.StatusFresh` 之类的字面量，
//    状态名改一个字就要改一片代码，且没有任何收益。
type Status string

const (
    // StatusFresh 可用。池子里空闲的号都是这个状态。
    StatusFresh Status = "fresh"
    // StatusInUse 被本节点的池子占着（在队列里排队 或 正在生图）。
    StatusInUse Status = "in_use"
    // StatusCooldown 冷却中（上游 429 且额度正常 ⇒ 偶发限流）。
    StatusCooldown Status = "cooldown"
    // StatusQuotaExhausted 额度用完，等额度重置。
    StatusQuotaExhausted Status = "quota_exhausted"
    // StatusNeedRefresh token 需要续期。
    StatusNeedRefresh Status = "need_refresh"
    // StatusSuspect 嫌疑窗口内（403 未超阈值）。
    StatusSuspect Status = "suspect"
    // StatusBanned 封禁（403 超阈值）。**没有到期时间**，只能人工。
    StatusBanned Status = "banned"
    // StatusDead 死号（续期失败）。**没有到期时间**，只能人工。
    StatusDead Status = "dead"
    // StatusDisabled 人工禁用。**没有到期时间**，只能人工。
    StatusDisabled Status = "disabled"
)

// ── 触发器 ──

// Trigger 是驱动状态机的事件。
type Trigger string

const (
    TriggerLeased          Trigger = "leased"           // 被领用
    TriggerSuccess         Trigger = "success"          // 生图成功
    TriggerUnauthorized    Trigger = "unauthorized"     // 401
    TriggerRateLimited     Trigger = "rate_limited"     // 429
    TriggerForbidden       Trigger = "forbidden"        // 403
    TriggerQuotaExhausted  Trigger = "quota_exhausted"  // 额度用完
    TriggerContentPolicy   Trigger = "content_policy"   // 策略拒绝（200 + 正文）
    TriggerTransient       Trigger = "transient"        // 5xx / 网络错
    TriggerRefreshSucceeded Trigger = "refresh_succeeded"
    TriggerRefreshFailed   Trigger = "refresh_failed"
    TriggerTimeElapsed     Trigger = "time_elapsed"     // 冷却/额度/嫌疑到期
    TriggerManualEnable    Trigger = "manual_enable"    // 人工解禁
    TriggerManualDisable   Trigger = "manual_disable"   // 人工禁用
)

// ── 状态机参数 ──

// Params 是一次状态迁移的输入参数。
type Params struct {
    // Now 本次迁移的基准时刻。零值 = time.Now()。
    Now time.Time
    // RetryAfter 冷却时长（429 的 Retry-After）。默认 60s。
    RetryAfter time.Duration
    // ResetAt 额度重置时刻（429 查到额度时用）。零值 = 不设。
    ResetAt time.Time
    // ForbiddenThreshold 403 累计到多少次转 banned。默认 3。
    ForbiddenThreshold int
    // SuspectWindow 嫌疑窗口时长。默认 30m。
    SuspectWindow time.Duration
    // QuotaRemaining 429 查到的剩余额度。
    // ⚠️ **nil = 查不到/未知**（不等于 0！）。>0 ⇒ 额度正常 ⇒ 回 fresh。
    QuotaRemaining *int
}

// ── 迁移结果 ──

// Transition 是一次状态迁移的结果。
type Transition struct {
    // Next 目标状态。
    Next Status
    // Until 目标状态的到期时刻（cooldown/quota_exhausted/suspect 用）；零值 = 永久。
    Until time.Time
    // CountForbidden 是否要把 forbidden_count +1。
    CountForbidden bool
    // ReleaseLease 是否需要释放租约。
    // ⚠️ **hotpool 下没有 DB 租约 ⇒ 这个字段一律忽略**（保留它是为了让搬过来的
    //    gateway 代码逐字编译通过 —— 它会读这个字段，但读了也只是忽略）。
    ReleaseLease bool
    // Reason 迁移原因（落进 last_error，便于审计）。不含任何凭据。
    Reason string
}

// ── 账号行 ──

// Account 是一个账号在 DB 里的完整一行，也是热池快照的来源。
type Account struct {
    ID int64
    Email string

    // ── 凭据 ──
    AccessToken  string
    RefreshToken string

    // ── 三个过期时刻（规格 §6.10）──
    // AccessTokenExpiresAt = 签发时刻 + expires_in（实测 864000s = 10 天）
    AccessTokenExpiresAt time.Time
    // RefreshTokenEarliestRefreshAt = refresh 响应的 earliest_refresh_at（服务端 now + 9 天）
    RefreshTokenEarliestRefreshAt time.Time
    // RefreshTokenExpiresAt = 保守估算：签发时刻 + 10 天
    RefreshTokenExpiresAt time.Time

    // ── 状态 ──
    Status     Status
    StatusUntil time.Time
    ForbiddenCount int
    UsedCount      int
    LastError      string

    // ── 设备身份 ──
    FingerprintID int
    DeviceID      string
    SessionID     string

    // ── 出口 ──
    ProxyURL      string
    ProxyIdentity string

    // ── 额度 ──
    // ImageRemaining **nil = 未知**（不等于 0）。
    ImageRemaining *int
    ImageResetAt    time.Time
    QuotaCheckedAt  time.Time

    CreatedAt time.Time
    UpdatedAt time.Time
}

// ── 热池快照 ──

// Snapshot 是热池队列里的一个元素。
//
// ⚠️ **快照里没有 RefreshToken** —— refresh token 只在续期 worker 里从 DB 现读。
//    它不进内存队列，就不会被日志/崩溃转储顺手带出去。
type Snapshot struct {
    ID             int64
    Email          string
    AccessToken    string
    AccessTokenExpiresAt time.Time
    FingerprintID  int
    DeviceID       string
    SessionID      string
    ProxyURL       string
    ProxyIdentity  string
    ImageRemaining *int
    UsedCount      int

    // Client 是**这个账号专属的** HTTP client（带 uTLS 画像 + 代理 + cookie jar）。
    // ⚠️ **一个 client 只服务一个账号** —— cookie jar 是账号态，混用就是串号。
    Client *imgapi.Client
}
```

### 4.3 状态机

#### 4.3.1 完整转移表

| 触发器 | 当前状态 | 目标状态 | until | 附带 |
|---|---|---|---|---|
| `Leased` | `fresh` | `in_use` | — | — |
| `Success` | `in_use` | `fresh` | — | — |
| `ContentPolicy` | `in_use` | `fresh` | — | 与 Success 同（账号没问题） |
| `Transient` | `in_use` | `fresh` | — | 记 last_error |
| `Unauthorized` | `in_use` | `need_refresh` | — | — |
| `RateLimited` | `in_use` | **查额度后定** | — | 见下 |
| `Forbidden` | `in_use` | `suspect` | now+SuspectWindow | forbidden_count+1；累计 ≥ 阈值 ⇒ `banned` |
| `QuotaExhausted` | `in_use` | `quota_exhausted` | ResetAt | — |
| `RefreshSucceeded` | `need_refresh` | `fresh` | — | — |
| `RefreshFailed` | `need_refresh` | `dead` | — | — |
| `TimeElapsed` | `cooldown`/`quota_exhausted`/`suspect` | `fresh` | — | — |
| `ManualEnable` | `disabled` | `fresh` | — | — |
| `ManualDisable` | 任意（除 `in_use`） | `disabled` | — | — |

⚠️ **`RateLimited` 的三岔**：

```
QuotaRemaining == nil   （查不到额度）⇒ cooldown，until = now + RetryAfter
QuotaRemaining != nil && *QuotaRemaining == 0 ⇒ quota_exhausted，until = ResetAt
QuotaRemaining != nil && *QuotaRemaining >  0 ⇒ fresh（号没问题，偶发限流）
```

⚠️ **`ManualDisable` 在 `in_use` 上直接报错** —— 规格 §6.11：正在生图 / 在队列里排着的号**禁止人工操作**（409）。

⚠️ **非法迁移返回 `ErrInvalidTransition`**（不是静默忽略）—— 静默忽略会让「状态没改对」这件事永远查不出来。

#### 4.3.2 `Step` 的函数契约

```go
// Step 跑一次状态迁移。
//
// 入参：a —— 当前账号状态（值拷贝，Step 不改它）；t —— 触发器；p —— 参数。
// 出参：(Transition, error) —— 迁移结果；非法迁移返回 ErrInvalidTransition。
//
// ⚠️ **纯函数**：不碰 DB、不碰网络、不改 a。
//    这是整套设计的基石 —— 状态迁移可以先在内存里算出来，再异步落库；
//    请求线程算一次、worker 算一次，两边结果必然一致。
func (a Account) Step(t Trigger, p Params) (Transition, error)
```

⚠️ **`Step` 与 gptrgtry 的 `pool.Account.Step` 语义逐字一致**，我们只是**重新实现一遍**放在自己的包里
（因为 `internal/pool` 整体不搬）⇒ 搬过来的 gateway 只需改 import 路径。

#### 4.3.3 错误分类 `Classify`

```go
// Classify 把一个上游错误分类成「触发器 + 参数」。
//
// 入参：err —— 上游返回的错误。
// 出参：(Trigger, Params, bool) —— 触发器、参数、是否认得出。
//      认不出时返回 ok=false ⇒ 调用方按 Transient 处理。
//
// ⚠️ **顺序是硬的：先判额度、再判策略** ——
//    额度用完与策略拒绝**都是 HTTP 200 + assistant 正文**，
//    先判策略会把「额度用完」误判成「策略拒绝」⇒ 账号被放回池子继续用 ⇒ 反复撞墙。
func Classify(err error) (Trigger, Params, bool)
```

| 上游现象 | 触发器 | 说明 |
|---|---|---|
| HTTP 401 | `Unauthorized` | |
| HTTP 403 | `Forbidden` | 403 在我们这套协议里基本就是账号侧问题 |
| HTTP 429 | `RateLimited` | 参数里带 `RetryAfter`（从响应头取），额度留给状态通道去查 |
| 额度为 0 的正文 | `QuotaExhausted` | 参数里带 `ResetAt` |
| 策略拒绝的正文 | `ContentPolicy` | **账号没问题** ⇒ 放回池子 |
| HTTP 5xx / 网络错 / 超时 | `Transient` | |
| 其它 | — | `ok=false`

### 4.4 存储层

#### 4.4.1 `Store` 接口

```go
package accountpool

// Store 是账号的持久化存储。
//
// ⚠️ **实现方必须保证 error 文本里不含任何凭据** —— 邮箱 / 口令 / token 一律不许出现。
type Store interface {
    // ── 读 ──

    // Get 按 id 取一个账号。
    // 入参：ctx；id。
    // 出参：(Account, error) —— 不存在返回 ErrNotFound。
    Get(ctx context.Context, id int64) (Account, error)

    // GetByEmail 按邮箱取一个账号。
    // 入参：ctx；email。
    // 出参：(Account, error) —— 不存在返回 ErrNotFound。
    GetByEmail(ctx context.Context, email string) (Account, error)

    // List 按条件列账号。
    // 入参：ctx；f —— 过滤条件（见 ListFilter）。
    // 出参：([]Account, error)。
    List(ctx context.Context, f ListFilter) ([]Account, error)

    // CountByStatus 统计各状态的账号数。
    // 入参：ctx。
    // 出参：(map[Status]int, error)。
    CountByStatus(ctx context.Context) (map[Status]int, error)

    // ── 写 ──

    // Insert 插入一个账号。
    // 入参：ctx；a —— 账号（Status 由调用方给，导入时是 fresh）。
    // 出参：(int64, error) —— 新账号 id；邮箱重复返回 ErrEmailExists。
    Insert(ctx context.Context, a Account) (int64, error)

    // ApplyTransition 落一次状态迁移（**带守卫**，一条语句一个事务）。
    // 入参：ctx；id —— 账号 id；expect —— 期望的当前状态（不匹配则**不写**，返回 ErrConflict）；
    //       t —— 迁移结果；usedCount —— 本次使用后的累计次数（< 0 表示不改）。
    // 出参：error。
    //
    // ⚠️ **守卫是并发安全的关键**：请求线程、worker、巡检三方都可能同时改一个号的
    //    状态 ⇒ 用「WHERE status = expect」做乐观锁，谁先谁赢，后来的直接冲突。
    ApplyTransition(ctx context.Context, id int64, expect Status, t Transition, usedCount int) error

    // SaveTokens 落 token + 三个过期时刻（**一条语句一个事务**）。
    // 入参：ctx；id；tok —— TokenSet。
    // 出参：error。
    //
    // ⚠️ **这个方法必须原子** —— §4.6.1 的写序要求「新 token 和新状态要一起落」，
    //    崩在中间 ⇒ 新 token 丢了、旧 refresh token 已失效 ⇒ 账号死了。
    SaveTokens(ctx context.Context, id int64, tok TokenSet) error

    // SetQuota 落额度。
    // 入参：ctx；id；q —— QuotaSet。
    // 出参：error。
    SetQuota(ctx context.Context, id int64, q QuotaSet) error

    // SetLastError 记最后一次错误（不含凭据）。
    // 入参：ctx；id；msg。
    // 出参：error。
    SetLastError(ctx context.Context, id int64, msg string) error

    // ── 事务 ──

    // WithTx 在一个事务里跑 fn。
    // 入参：ctx；fn —— 回调，参数是同一事务里的 Store 视图。
    // 出参：error。
    // ⚠️ **嵌套调用返回 ErrNestedTx**（照搬 gptrgtry 的约定）。
    WithTx(ctx context.Context, fn func(Store) error) error

    // Close 关库。
    Close() error
}

// ListFilter 是列账号的过滤条件。
type ListFilter struct {
    // Status 状态白名单（空 = 不限）。
    Status []Status
    // ExcludeIDs 要排除的 id（热池里已有的号，避免重复装载）。
    ExcludeIDs []int64
    // ExpiresBefore 只返回 access_token 在这个时刻之前就过期的（找待续期的）。
    ExpiresBefore *time.Time
    // UntilPassed 只返回 status_until 已经到期的。
    UntilPassed bool
    // OrderBy 排序："used_count"（默认，轮换规则）/ "expire"（找最早过期的）/ ""（按 id）。
    OrderBy string
    // Limit 上限；<= 0 表示不限。
    Limit int
}

// TokenSet 是一组 token 与它们的过期时刻。
type TokenSet struct {
    AccessToken  string
    RefreshToken string
    AccessTokenExpiresAt time.Time
    RefreshTokenEarliestRefreshAt time.Time
    RefreshTokenExpiresAt time.Time
}

// QuotaSet 是一组额度信息。
type QuotaSet struct {
    // Remaining **nil = 未知**（不等于 0）。
    Remaining *int
    ResetAt   time.Time
    CheckedAt time.Time
}

// ── 错误 ──

var (
    ErrNotFound       = errors.New("账号不存在")
    ErrEmailExists    = errors.New("邮箱已存在")
    ErrNoAvailableAccount = errors.New("没有可用账号")
    ErrConflict       = errors.New("账号状态已被别人改过")
    ErrInvalidTransition = errors.New("非法的状态迁移")
    ErrNestedTx       = errors.New("不能在事务里再开事务")
)
```

#### 4.4.2 SQLite 实现

```go
// SQLiteOptions 是 SQLite 存储的可调项。
type SQLiteOptions struct {
    // DSN 连接串。空 = 默认
    // "file:accounts.db?_pragma=journal_mode(WAL)&_pragma=busy_timeout(5000)&_txlock=immediate"
    DSN string
    // MaxOpenConns 连接数上限。<= 0 时用 1（SQLite 写锁串行，照搬 gptrgtry）。
    MaxOpenConns int
    // Logger 日志器。
    Logger *slog.Logger
}

// NewSQLiteStore 打开（或创建）账号库。
// 入参：opts。
// 出参：(*sqliteStore, error) —— 实现 Store 接口。
func NewSQLiteStore(opts SQLiteOptions) (Store, error)
```

- DSN：`file:accounts.db?_pragma=journal_mode(WAL)&_pragma=busy_timeout(5000)&_txlock=immediate`（照搬 gptrgtry）
- `SetMaxOpenConns(1)`（照搬 gptrgtry）—— SQLite 写锁串行
- ⚠️ **没有迁移机制**（照搬 gptrgtry）—— 但 gptimg2 是**新库**，schema 直接改 DDL 即可

```sql
CREATE TABLE IF NOT EXISTS accounts (
    id                              INTEGER PRIMARY KEY AUTOINCREMENT,
    email                           TEXT    NOT NULL UNIQUE,
    access_token                    TEXT    NOT NULL DEFAULT '',
    refresh_token                   TEXT    NOT NULL DEFAULT '',
    access_token_expires_at         TIMESTAMP,
    refresh_token_earliest_refresh_at TIMESTAMP,
    refresh_token_expires_at        TIMESTAMP,
    status                          TEXT    NOT NULL DEFAULT 'fresh',
    status_until                    TIMESTAMP,
    fingerprint_id                  INTEGER NOT NULL DEFAULT 0,
    device_id                       TEXT    NOT NULL DEFAULT '',
    session_id                      TEXT    NOT NULL DEFAULT '',
    proxy_url                       TEXT    NOT NULL DEFAULT '',
    proxy_identity                  TEXT    NOT NULL DEFAULT '',
    image_remaining                 INTEGER,          -- NULL = 未知
    image_reset_at                  TIMESTAMP,
    quota_checked_at                TIMESTAMP,
    forbidden_count                 INTEGER NOT NULL DEFAULT 0,
    used_count                      INTEGER NOT NULL DEFAULT 0,
    last_error                      TEXT    NOT NULL DEFAULT '',
    created_at                      TIMESTAMP NOT NULL,
    updated_at                      TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_accounts_status        ON accounts(status);
CREATE INDEX IF NOT EXISTS idx_accounts_access_expire ON accounts(access_token_expires_at);
CREATE INDEX IF NOT EXISTS idx_accounts_used_count    ON accounts(used_count);
```

⚠️ **`image_remaining` 是可空的 INTEGER** —— SQLite 用 NULL 表示「未知」，不能拿 0 冒充。

#### 4.4.3 关键查询

| 用途 | SQL 骨架 |
|---|---|
| **补货器装载** | `WHERE status='fresh' AND (access_token_expires_at IS NULL OR access_token_expires_at > :now+margin) AND id NOT IN (:exclude) ORDER BY used_count ASC, id ASC LIMIT :n` |
| **巡检①清孤儿** | `WHERE status='in_use' AND id NOT IN (:live) AND id NOT IN (:pending)` |
| **巡检②找待续期** | `WHERE status IN ('fresh','need_refresh') AND (access_token_expires_at < :now+24h OR status='need_refresh') ORDER BY access_token_expires_at ASC LIMIT :n` |
| **巡检③到期回池** | `WHERE status IN ('cooldown','quota_exhausted','suspect') AND status_until <= :now LIMIT :n` |

⚠️ **补货器按 `used_count` 升序** —— 这是**轮换规则**：用得多的号排后面。

### 4.5 热池 `Pool`

#### 4.5.1 配置与构造

```go
// PoolOptions 是热池的可调项。
type PoolOptions struct {
    // Store 持久化层。必填。
    Store Store

    // Concurrency 网关并发上限（决定水位）。默认 4。
    Concurrency int

    // QueueCap 热池队列容量。0 = Concurrency * 3。
    QueueCap int

    // TokenValidMargin 准入/出队二次校验的余量。默认 5m。
    TokenValidMargin time.Duration

    // RefreshAhead 提前续期量（巡查用）。默认 24h。
    RefreshAhead time.Duration

    // ForbiddenThreshold 403 累计到多少次转 banned。默认 3。
    ForbiddenThreshold int

    // SuspectWindow 嫌疑窗口。默认 30m。
    SuspectWindow time.Duration

    // RefillInterval 补货器周期。默认 1s。
    RefillInterval time.Duration

    // RefillBackoffMax 补货退避上限。默认 30s。
    RefillBackoffMax time.Duration

    // InspectInterval 巡检周期。默认 5s。
    InspectInterval time.Duration

    // InspectBatch 巡检每类职责一轮最多处理几条。默认 5。
    InspectBatch int

    // RefreshTimeout 续期调上游的超时。默认 30s。
    RefreshTimeout time.Duration

    // RetireTimeout 退场处理（含查额度）的超时。默认 10s。
    RetireTimeout time.Duration

    // QuotaTimeout 查额度的超时。默认 15s。
    QuotaTimeout time.Duration

    // StateConcurrency 状态通道并发。默认 2。
    StateConcurrency int

    // ClientFactory 造 per-account HTTP client。nil = 用默认工厂。
    ClientFactory func(a Account) (*imgapi.Client, error)

    // Now 时钟。默认 time.Now。
    Now func() time.Time

    // Logger 日志器。
    Logger *slog.Logger
}

// Pool 是内存热池。
type Pool struct { /* ... */ }

// NewPool 构造热池（**不启动**，启动用 Start）。
// 入参：opts。
// 出参：(*Pool, error) —— 参数非法时返回错误。
func NewPool(opts PoolOptions) (*Pool, error)

// Start 启动热池。
// 入参：ctx —— 生命周期。
// 出参：error。
//
// ⚠️ **启动顺序是硬的**（规格 §6.4.1）：
//   ① 启动复位（in_use → fresh）
//   ② 补货器
//   ③ 两个 worker（续期 / 状态）
//   ④ 巡检
//   复位必须在补货器之前 ⇒ 否则复位出来的号会和补货器捞到的号重复入队。
func (p *Pool) Start(ctx context.Context) error

// Stop 停止热池与所有 worker。
// 入参：ctx —— 等待超时。
// 出参：error。
func (p *Pool) Stop(ctx context.Context) error
```

#### 4.5.2 对外的取号 / 归还

```go
// Lease 是一次领用。
type Lease struct {
    // Account 账号快照（凭据、指纹、出口都在里面）。
    Account Snapshot
    // Client 这个账号专属的 HTTP client。**请求线程直接用它发请求**，不要另建。
    Client *imgapi.Client
}

// Acquire 领用一个账号。
// 入参：ctx；candidates —— 候选账号 id 列表。
// 出参：(Lease, error) —— 没有可用账号返回 ErrNoAvailableAccount。
//
// ⚠️ **candidates 在生产路径上永远是 nil**（gateway 只有一处 `Acquire(ctx, nil)`），
//    保留它是为了让搬过来的 gateway 逐字编译通过。
//    非 nil 时按谓词取：队列里不满足的元素进 pending 暂存，**不丢件**。
func (p *Pool) Acquire(ctx context.Context, candidates []int64) (Lease, error)

// Release 归还一个账号。
// 入参：ctx；l —— 领用时拿到的 Lease；t —— 结果触发器；pr —— 参数。
// 出参：(Transition, error) —— **请求线程能立刻算出的**迁移结果；
//                              ⚠️ 429 的最终状态以 worker 落库为准（要查额度才知道）。
//
// ⚠️ **本方法绝不阻塞在 SQLite 上**：状态落库由状态通道异步完成（规格 §6.5）。
func (p *Pool) Release(ctx context.Context, l Lease, t Trigger, pr Params) (Transition, error)

// RemoveAccount 强制把一个账号从热池里摘除。
// 入参：ctx；id。
// 出参：bool —— 是否摘掉了。
//
// ⚠️ 用于「强制摘除 / 换出口 / 人工处理」—— 队列里的快照还在的话，
//    禁用操作就形同虚设（快照还会被领出去）。
func (p *Pool) RemoveAccount(ctx context.Context, id int64) bool

// UpdateTokens 就地更新热池里某个账号快照的 token 与过期时刻。
// 入参：ctx；id —— 账号 id；access —— 新 access_token；expiresAt —— 新过期时刻。
// 出参：bool —— 是否更新到了（在队列里才更新得到）。
//
// ⚠️ **不改变队列顺序** —— 用 queue.UpdateIf 原地改，不摘了再推。
// ⚠️ 账号正在生图（inflight）时不在队列里 ⇒ 返回 false，
//    调用方（续期 handler）改用 RecordPendingToken 记下来，等归还时替换。
func (p *Pool) UpdateTokens(ctx context.Context, id int64, access string, expiresAt time.Time) bool

// RecordPendingToken 记下一个「正在飞行中的账号」的新 token。
// 入参：ctx；id；access；expiresAt。
// 出参：bool。
//
// ⚠️ 账号在生图途中被续期了 ⇒ 归还时手里那份快照的 token 是旧的 ⇒
//    归还前用这个新值替换，否则下一个请求会拿着刚被换掉的 token 去打上游。
func (p *Pool) RecordPendingToken(ctx context.Context, id int64, access string, expiresAt time.Time) bool

// TakePendingToken 取走并清掉一个账号的待替换 token。
// 入参：ctx；id。
// 出参：(access string, expiresAt time.Time, ok bool)。
func (p *Pool) TakePendingToken(ctx context.Context, id int64) (access string, expiresAt time.Time, ok bool)

// Stats 热池统计。
func (p *Pool) Stats() PoolStats

// PoolStats 是热池的运行期计数与快照。
type PoolStats struct {
    Queued      int            // 队列里排队
    InFlight    int            // 正在生图
    Live        int            // queued + inflight（= DB 里的 in_use）
    Capacity    int            // 水位目标
    StateCounts map[Status]int // 各状态账号数（来自 DB）
    LastRefill  time.Time
    LastInspect time.Time
}
```

#### 4.5.3 `Acquire` 的完整流程

```
① 出队
   candidates 为空 ⇒ Pop()（FIFO 队头）
   candidates 非空 ⇒ PopIf(命中 candidates)
② 空 ⇒ **同步补一次货**（一次有界 DB 查询，毫秒级）⇒ 再出队
③ 仍空 ⇒ ErrNoAvailableAccount（⇒ 网关 503）
④ **出队二次校验**：
   - token 剩余 ≤ TokenValidMargin(5m) ⇒ **不发出去**：
     丢弃快照 + 从池里摘除 + 投递续期任务 ⇒ 换下一个（回到 ①）
   - 账号已被人工摘除（不在 live 里）⇒ 丢弃 ⇒ 回到 ①
⑤ 领用：标记 inflight；快照 UsedCount +1（**只在内存里加**）
⑥ 组装 Lease 返回
```

⚠️ **第 ⑤ 步的 used_count 只在内存加，DB 里的值由归还时的状态通道一起写**（§4.6.2）。
⇒ **请求路径上一次 DB 写都没有** —— 这是「取号不查 DB」的红利。

⚠️ **第 ④ 步的二次校验是第一道防线**：快照过期就发出去 ⇒ 上游回 401 ⇒ 白跑一趟，
**还把好号误判成坏的**（401 → 续期 → 也许失败 → dead）。

#### 4.5.4 `Release` 的完整流程（归还分流）

```
① 从 inflight 移除
② 按触发器分流：
   ┌──────────────────┬───────────┬──────────────────────────────┐
   │ 触发器           │ 快照      │ 投递到哪个通道                │
   ├──────────────────┼───────────┼──────────────────────────────┤
   │ Success          │ 回队列    │ 状态通道（写回 fresh）          │
   │ ContentPolicy    │ 回队列    │ 状态通道（写回 fresh）          │
   │ Transient        │ 丢弃      │ 状态通道（写回 fresh + 记错）    │
   │ Unauthorized     │ 丢弃      │ **续期通道**（Force=true）      │
   │ Forbidden        │ 丢弃      │ 状态通道（403 累计）            │
   │ RateLimited      │ 丢弃      │ 状态通道（**里面查额度**）       │
   │ QuotaExhausted   │ 丢弃      │ 状态通道（额度用完）            │
   └──────────────────┴───────────┴──────────────────────────────┘
③ 触发一次补货信号（丢号了 ⇒ 立刻补）
④ 返回 Transition（**不等 worker**）
```

⚠️ **「丢弃」的含义**：快照从队列里移除 + 从 live 里移除（账号不再被本节点占着）
⇒ **DB 状态什么时候改，交给 worker 异步做**。

⚠️ **窗口期**：「丢弃」到「worker 落库」之间，DB 里还是 `in_use`。
⇒ 这段时间里补货器不会捞它（它只捞 `fresh`）⇒ **不会重复入队**。
⇒ 巡检的孤儿判定要把这段窗口排除掉（见 §4.6.3 的 `pending` 集合）。

⚠️ **成功归还也是异步写** ⇒ 刚还回队列的号在 DB 里还短暂是 `in_use`。
⇒ 控制台会显示它「使用中」⇒ **这是有意的**（宁可暂时不可操作，
也不要写出一个「看起来空闲、实际在队列里」的状态）。

#### 4.5.5 补货器

```
水位不足（队列长度 < Concurrency × 3）
  → 从 SQLite 读 ListLoadable：status=fresh + token 未过期 + 不在 live 里
  → 按 used_count 升序
  → 逐个装配：指纹模板 + device_id + 出口代理 + **per-account HTTP client**
  → **写 DB：fresh → in_use**（ApplyTransition，expect=fresh）
  → 建快照 → 推入队列 → 标记 queued
```

⚠️ **退避**：DB 里没有合格号时（都过期 / 都死 / 都 quota_exhausted），
别每 1s 都去查一遍 ⇒ **指数退避 1s → 2s → 4s → … → 30s 封顶**，一旦补上就复位。

⚠️ **DB 写与入队的顺序**：先写 DB（fresh→in_use）再入队。
⇒ 崩在中间 ⇒ 这个号在 DB 里是 `in_use` 但不在队列里 ⇒ **孤儿** ⇒ 巡检①会把它复位。

#### 4.5.6 启动复位

```go
// ResetInUseOnStart 把 DB 里所有 in_use 的账号复位为 fresh。
// 入参：ctx。
// 出参：(int, error) —— 复位了几个。
//
// ⚠️ **只在进程启动时调一次**。
// 安全：上一个进程已经死了，没有任何请求在跑；多节点时每节点池子独立、号不共享。
func (s *sqliteStore) ResetInUseOnStart(ctx context.Context) (int, error)
```

#### 4.5.7 内存里的三个集合（内部状态，控制台只看得到合并后的结果）

```go
// Pool 内部维护三个集合（都带锁）：
//
//   queued  map[int64]bool  —— 在热池队列里排着
//   live    map[int64]bool  —— 被本节点占着（queued ∪ 正在生图）
//   pending map[int64]time.Time —— 已投递任务、还在等 worker 落库
//
// ⚠️ **live 不是「队列里的」** —— 正在生图的号不在队列里，
//    但它同样被本节点占着（DB 里是 in_use）⇒ 只比 queued 会把它误判成孤儿。
// ⚠️ **pending 是为了「快照已丢弃、状态还没落库」那段窗口** ——
//    这段时间里 DB 还是 in_use、号已经不在 live 里 ⇒ 不排除它就会被误判成孤儿。
```

| 集合 | 加进去的时机 | 拿掉的时机 |
|---|---|---|
| `queued` | 补货器把快照推进队列 | 出队领用时；被 `RemoveAccount` 摘除时 |
| `live` | 补货器装载进池时 | 快照被丢弃（401/403/429/额度）时；退场落库后 |
| `pending` | 投递任务到任一通道时 | worker 落库成功后（带一个 60s 的兜底过期） |

⚠️ **`live` 与 DB 的 `in_use` 是一一对应的** —— 两者不一致的窗口只有毫秒级（异步落库）。
⇒ 控制台以 DB 为准，内存集合只用于「孤儿判定」和「补货去重」（§4.6.3）。

### 4.6 三类后台处理

#### 4.6.0 三个处理器的配置

```go
// RefreshOptions 是续期处理器的可调项。
type RefreshOptions struct {
    // Store 存储层（必填）。
    Store Store
    // Pool 热池（必填）—— 续期成功后要把账号放回池子 / 更新快照。
    Pool *Pool
    // Refresher 调上游刷新的动作。必填。
    // ⚠️ 入参：refresh_token；出参：新 token + 三个过期时刻。
    Refresher TokenRefresher
    // RefreshAhead 提前续期量。默认 24h。
    RefreshAhead time.Duration
    // Now 时钟。默认 time.Now。
    Now func() time.Time
    // Logger 日志器。
    Logger *slog.Logger
}

// TokenRefresher 是刷新的动作。
type TokenRefresher interface {
    // Refresh 刷一组 token。
    // 入参：ctx；refreshToken —— 旧的 refresh token（**每次用都轮换**）。
    // 出参：(TokenSet, error) —— 新 token 与过期时刻；出错时 error 要能判出
    //      「invalid_grant（token 失效）」与「网络错/5xx（可重试）」两类。
    Refresh(ctx context.Context, refreshToken string) (TokenSet, error)
}

// StateOptions 是状态处理器的可调项。
type StateOptions struct {
    // Store 存储层（必填）。
    Store Store
    // Pool 热池（必填）—— 退场时要摘除账号、释放 client。
    Pool *Pool
    // Quota 额度探针（429 时用）。可为 nil ⇒ 429 一律当 cooldown。
    Quota QuotaProber
    // ForbiddenThreshold 403 累计阈值。默认 3。
    ForbiddenThreshold int
    // SuspectWindow 嫌疑窗口。默认 30m。
    SuspectWindow time.Duration
    // Now 时钟。默认 time.Now。
    Now func() time.Time
    // Logger 日志器。
    Logger *slog.Logger
}

// QuotaProber 是额度探针。
type QuotaProber interface {
    // ProbeQuota 查一个账号的生图额度。
    // 入参：ctx；acc —— 账号（**用它的 access_token 与出口**）。
    // 出参：(remaining *int, resetAt time.Time, err error) ——
    //      ⚠️ **remaining == nil 表示查不到/未知**（不等于 0）。
    ProbeQuota(ctx context.Context, acc Account) (remaining *int, resetAt time.Time, err error)
}

// InspectorOptions 是巡检器的可调项。
type InspectorOptions struct {
    // Store 存储层（必填）。
    Store Store
    // Pool 热池（必填）—— 巡检要知道「哪些号在池里」（live 集合）。
    Pool *Pool
    // Refresh 续期任务的投递器（必填）—— 巡检②要往续期通道投递。
    Refresh *worker.Dispatcher[RefreshTask]
    // Batch 每类职责一轮最多处理几条。默认 5。
    Batch int
    // RefreshAhead 提前续期量。默认 24h。
    RefreshAhead time.Duration
    // OrphanGrace 孤儿判定的宽限期。默认 60s。
    // ⚠️ 用来排除「快照已丢弃、状态还没落库」的那段窗口。
    OrphanGrace time.Duration
    // Now 时钟。默认 time.Now。
    Now func() time.Time
    // Logger 日志器。
    Logger *slog.Logger
}
```

#### 4.6.1 续期通道 `RefreshHandler`

```go
// RefreshTask 是一个待续期任务。
type RefreshTask struct {
    // ID 账号 id。
    ID int64
    // Force 是否强制续。
    // ⚠️ **true = 事件来源**（刚被 401 打过 ⇒ token 确实有问题，不看状态也续）；
    // **false = 巡查来源**（要过二次判定）。
    Force bool
    // Requeue 续期成功后是否回热池。
    // ⚠️ **true = 401 路径**（这个号是从池子里被摘下来的，续好了要回去）；
    // **false = 巡查路径**（这个号本来就不在池子里，续好了留在 DB 等补货器捞）。
    Requeue bool
}

// RefreshHandler 处理待续期账号。
type RefreshHandler struct { /* ... */ }

// NewRefreshHandler 构造续期处理器。
// 入参：opts —— 见 RefreshOptions。
// 出参：*RefreshHandler。
func NewRefreshHandler(opts RefreshOptions) *RefreshHandler

// Handle 处理一个续期任务（**已带 ctx 超时**）。
// 入参：ctx；t —— 任务。
// 出参：error —— nil = 处理完毕（成功或判定为不需要续）；
//                 非 nil = 处理失败，交给 worker 重试。
func (h *RefreshHandler) Handle(ctx context.Context, t RefreshTask) error
```

**`Handle` 的完整流程**（顺序是硬的）：

```
① 重读 DB（**不信任任务里的快照** —— 状态可能已经变了）
   ⚠️ **重读的这一份里才有最新的 refresh_token** —— 快照里不带它（D6），
      而且 refresh_token 每次用都轮换、旧值立刻失效 ⇒ **必须用 DB 里的当前值**，
      拿着「投递任务时那一瞬间的旧值」去续期会拿到 400 invalid_grant ⇒ **好号被判 dead**。
② 二次判定：
   - Force == false ⇒
       状态不是 need_refresh **且** token 剩余 > RefreshAhead ⇒ **跳过**（return nil）
       （已经有人续过了 ⇒ 幂等，不需要额外的去重表）
③ **先落 need_refresh**（ApplyTransition，expect=当前状态）
   ⚠️ 必须在调上游之前 —— 上游调用途中崩了，这个号在库里是「待续期」，
      巡检会捡起来重试。顺序反了 ⇒ 崩了就没人知道这个号要续期。
④ 调上游 refresh（ctx 30s）
   ⚠️ **客户端由账号的身份档案造**（identity.AuthClient）⇒ 同一个出口 IP、
      同一个 UA / 语言 / 时区 / TLS 画像 ⇒ **续期不是「换设备」**。
⑤ 成功 ⇒ **先落库**（SaveTokens：新 access + 新 refresh + 三个过期时刻）
   ⚠️ 必须原子 —— refresh token 每次用都轮换、旧值立刻失效。
      崩在「续期成功」和「落库」之间 ⇒ 新 token 丢了、旧 refresh 已失效 ⇒ **账号救不回来**。
⑥ 再更新内存：
   - 账号在队列里 ⇒ **就地更新快照**（token + 过期时刻），顺序不变
   - 账号在飞行中 ⇒ 记进 pendingToken，等归还时替换
   - 账号不在池子里 ⇒ 什么都不做（留在 DB 里）
   - t.Requeue == true ⇒ 把账号重新装进热池（造快照 + client + 推队列 + 写 fresh→in_use）
⑦ 失败 ⇒ 分两种：
   - **invalid_grant / refresh token 失效** ⇒ 落 dead（永不回池）+ 从池里摘除 + 释放 client
     ⚠️ **这类失败不是「处理失败」** —— 账号已经没救了 ⇒ return nil（别重试）
     ⚠️ **但要区分「真失效」与「并发轮换竞态」** —— 真失效是 refresh_token_invalidated /
        invalid_grant；网络错 / 5xx / 解析错**一律不算死**（宁可多等一轮，也别把好号打死）
   - **网络错 / 5xx** ⇒ 保持 need_refresh ⇒ **return err**（交给 worker 重试；
     重试耗尽后由巡检②重新投递 ⇒ 自愈）
```

⚠️ **第 ② 步就是规格 §6.5.1 说的「消费时二次判定」** ⇒ 天然幂等，不需要去重表。

#### 4.6.2 状态通道 `StateHandler`

⚠️ **命名说明**：规格里这条通道叫「退场通道」，但它实际承载**所有状态落库任务**
（成功写回 fresh 也走它）。⇒ 这里改叫**状态通道**，`StateTask` / `StateHandler`。

```go
// StateTask 是一个状态落库任务。
type StateTask struct {
    // ID 账号 id。
    ID int64
    // Trigger 结果触发器。
    Trigger Trigger
    // Params 迁移参数。
    Params Params
    // UsedCount 本次使用后的累计次数（-1 = 不改）。
    UsedCount int
    // LastError 错误摘要（不含凭据）。空 = 不改。
    LastError string
}

// StateHandler 处理状态落库任务。
type StateHandler struct { /* ... */ }

func NewStateHandler(opts StateOptions) *StateHandler

// Handle 处理一个状态任务。
func (h *StateHandler) Handle(ctx context.Context, t StateTask) error
```

**`Handle` 的流程**：

```
① 重读 DB
② **守卫**：当前状态不是 in_use ⇒ return nil（已被别人改过 ⇒ 幂等跳过）
③ Trigger == RateLimited ⇒ **查额度**（ctx 15s，不消耗生图次数）—— **三条支路**：

   ┌─ 探测返回 401（token 失效）
   │   ⇒ **这不是额度问题，是 token 的问题**
   │   ⇒ 落 need_refresh + 投递续期任务(Force=true, Requeue=true) ⇒ **不是 cooldown**
   │
   ├─ 探测失败（网络错 / 5xx / 超时）
   │   ⇒ **重试 1~2 次**（间隔 ~1s）—— 目的是确认「不是网络抖动」
   │   ⇒ 重试后成功 ⇒ 按额度结果走（下面那两条）
   │   ⇒ 仍失败 ⇒ **落 cooldown**（until = now + RetryAfter，缺省 60s）+ 记 last_error
   │
   └─ 探测成功
       - remaining == 0  ⇒ Params.QuotaRemaining = &0；Params.ResetAt = 额度重置时刻
       - remaining >  0  ⇒ Params.QuotaRemaining = &n  ⇒ 回 fresh（号没问题，偶发限流）
       - remaining == nil ⇒ 上游 200 但**没报数** ⇒ 这是**确定性**结果，重试没意义
                            ⇒ **落 cooldown** + 记 last_error

   ⚠️ **重试放在状态处理器内部**，不进 worker 的通用重试机制 ——
      它有明确语义（确认网络抖动），而 worker 的重试是「任务失败再来一遍」。两者别混。
   ⚠️ 重试窗口最长 ≈ 15s×2 + 1s ≈ 31s，**在孤儿判定的 60s 宽限期之内**
      ⇒ 这段时间里这个号不会被误判成孤儿。
④ tr, err := acc.Step(t.Trigger, t.Params)
   ⚠️ **Step 是纯函数** ⇒ 请求线程算过一次、这里再算一次，结果必然一致。
⑤ ApplyTransition(ctx, id, expect=in_use, tr, t.UsedCount)
⑥ 附带处理：
   - Forbidden ⇒ **释放 client**（连接与指纹画像不留在内存里）
   - QuotaExhausted ⇒ 同样释放 client
   - Successful ⇒ 什么都不用做（快照已经回队列了）
   ⚠️ **不记「出口跑过号」** —— 出口可以共用（D12）。
```

⚠️ **第 ③ 步「每次 429 都查一次额度」**是用户明确定的规则（规格 §6.5.4）。

⚠️ **额度正常就放回 `fresh` 不会死循环**：归还时 used_count 已 +1 ⇒ 它比别的号「用得多」
⇒ 补货器按 used_count 升序捞 ⇒ **它排到后面去了**。轮换规则天然兜住。

#### 4.6.3 巡检 `Inspector`

```go
// Inspector 巡检账号池。
type Inspector struct { /* ... */ }

func NewInspector(opts InspectorOptions) *Inspector

// Inspect 跑一轮巡检。
// 入参：ctx —— 带超时的上下文。
// 出参：(int, error) —— 本轮处理的总条数与错误。
//
// ⚠️ **三类职责依次执行，每类一轮最多 InspectBatch(默认 5) 条** ⇒ 一轮最多 15 条。
//    （规格 §6.5.7 写的是「每轮最多处理 5 条」；这里明确成「每类 5 条」——
//    巡检周期 5s，即使 15 条也是 3 条/秒，够用。）
func (i *Inspector) Inspect(ctx context.Context) (int, error)
```

| # | 职责 | 查什么 | 做什么 | 打上游？ |
|---|---|---|---|---|
| ① | **清孤儿** | DB `in_use` 且**不在（live ∪ pending）** | 复位为 `fresh` | ❌ |
| ② | **找待续期的** | DB `fresh` 且 token 剩余 < 24h，**或** DB `need_refresh`（续期没成功过） | 投递续期任务（Force=false, Requeue=false） | ✅（refresh） |
| ③ | **到期回池** | DB `status_until` 已到（cooldown / quota_exhausted / suspect） | 改回 `fresh` | ❌ |

⚠️ **①的比对集合必须是「live ∪ pending」**：
- `live` = 队列里 + 正在生图（正在生图的号不在队列里，只比 live 会把它误判成孤儿）
- `pending` = **最近 60s 内投递过任务、还在等 worker 落库的 id**
  ⇒ 「快照已丢弃、状态还没落」的那段窗口期里，它**不算孤儿**。

⚠️ **②为什么必需**：池子里**躺着的号（没被捞进队列的那些）没有任何事件源**
—— 没被用过就不会 401 ⇒ 不主动续期，**10 天后它们的 token 集体过期**。
⇒ 某天队列里的号全被封了，补货器去捞它们 ⇒ **捞上来的是一批 token 全过期的死号**
⇒ 全 401 → 全 `dead`。**没有定时扫描，池子会在 10 天后变成一个死号坟场（而且是静默的）。**

⚠️ **②覆盖 `need_refresh` 是必需的**：续期 worker 因为网络错耗尽重试后，
账号停在 `need_refresh` ⇒ 补货器不会捞它（它只捞 fresh）⇒ **只有巡检能救它**。

⚠️ **③要保留 `forbidden_count`** —— 反复 403 的号跨窗口累计，最终转 `banned`。

#### 4.6.4 额度巡检 handler

```go
// QuotaTask 是一个额度巡检任务。
type QuotaTask struct {
    // ID 账号 id。
    ID int64
}

// QuotaHandler 刷账号的生图额度。
type QuotaHandler struct { /* ... */ }

func NewQuotaHandler(opts QuotaOptions) *QuotaHandler

// Handle 查一次额度并落库。
// 入参：ctx（带超时）；t。
// 出参：error。
//
// ⚠️ **只对非 dead/banned/disabled 的号刷**（规格 §8）。
// ⚠️ **不消耗生图次数**（走 conversation/init，不是生图）。
// ⚠️ **Remaining == nil 是「未知」不是 0** ⇒ 落库时保持 NULL。
func (h *QuotaHandler) Handle(ctx context.Context, t QuotaTask) error
```

⚠️ **它打上游** ⇒ N 个号 × 每 120 分钟 ⇒ **必须限并发**（别把上游打爆）。
⚠️ **额度数据是陈旧的**（最多旧一个巡检周期）⇒ 控制台**必须显示「额度采集时间」**（O8）。

#### 4.6.5 上游文件清理 handler

```go
// UpstreamFileTask 是一个待删的上游资产。
type UpstreamFileTask struct {
    // FileID 上游资产 id。
    FileID string
    // AccountID 拥有它的账号（删要用它的身份）。
    AccountID int64
    // FileSizeBytes 资产大小（用于存储压力兜底）⇒ 取上游的 file_size_bytes。
    FileSizeBytes int64
}

// UpstreamFileHandler 清理上游云存储里的资产。
type UpstreamFileHandler struct { /* ... */ }

func NewUpstreamFileHandler(opts UpstreamFileOptions) *UpstreamFileHandler

// Handle 删一个上游资产。
// 入参：ctx；t。
// 出参：error —— 删失败 ⇒ 走 worker 重试；连续失败 ⇒ 记账 + 告警。
//
// ⚠️ **删除端点已实证**（2026-12-04）—— `POST /backend-api/files/library/files/delete-batch`（批量）。
// ⚠️ **删除要用账号自己的身份**（identity.AuthClient）⇒ 同一出口、同一浏览器。
// ⚠️ **删除需要清单接口才有的三个字段**（library_file_id / parent_directory_id / file_name）
//    ⇒ 本 handler 只负责「批量删」；「补字段」由同步环节负责（§4.13.7）。
func (h *UpstreamFileHandler) Handle(ctx context.Context, t UpstreamFileTask) error
```

**上游文件账本**（新表，规格 §9 + O6③）：

```sql
-- ⚠️ **upstream_files 的表结构不在这里** —— 单一真相在 **§4.13.5**
--    （那张表同时承担「账号 / 会话 / 缓存时间」三个维度 + 清理账本，
--      列：account_id / session_id / expires_at / api_key_id /
--          file_id / image_type / conversation_id / library_file_id /
--          parent_directory_id / file_name / mime_type / file_size_bytes /
--          state / created_at / synced_at / deleted_at）
```

**两种 `image_type` 的保留期不同**（2026-12-04 细化）：

| image_type | 是什么 | 保留期 | 理由 |
|---|---|---|---|
| `upload` | **我们上传的参考图** | **同步到它之后立刻删**（⚠️ 不是「子请求结束即删」—— 删除要 `library_file_id`，只有同步才有 ⇒ §4.13.5「两段式」） | 参考图是中间产物，不是交付物；它是我们**放进去**的，最该早点清 |
| `download` | ChatGPT 生成的图 | **`url` 模式 ⇒ 1h / 24h 可配**；**`b64_json` 模式 ⇒ 生成结束就删** | 交付物 —— `url` 模式的签名 URL 有效期 1h，必须保证 URL 有效期内文件还在 |

**清理逻辑**（每 1 分钟一轮）：

```
① 按保留期捞：created_at < now - retention 且 deleted_at IS NULL
   ⚠️ **'upload' 的不在这里捞** —— 它**同步到之后立刻删**（§4.12.5 ②e）
② ⚠️ **存储压力兜底**：若某账号「未删字节数」逼近 500MB（阈值可配，默认 400MB）
   ⇒ **不等保留期**，立刻清该账号最老的文件
   ⇒ 否则会出现「号看着还活着、但生不了图」—— 最难查的那类故障
③ 调上游删除 ⇒ 成功记 deleted_at；失败 ⇒ worker 重试
```

⚠️ **保留期必须 > 我们自己签的 URL 有效期**（`upstream_retention` 2h > `imgurl.ttl` 1h）⇒ 调用方什么时候来取都拿得到。

### 4.7 退场时的资源处置

| 资源 | 处置 | 为什么 |
|---|---|---|
| per-account HTTP client | **销毁**（关连接） | 否则连接与指纹画像泄漏在内存里 |
| 代理绑定 / 指纹绑定 | **保留**在账号行 | 审计：死在哪条出口上要看得到 |
| 凭据 | 保留 | 只在「抹除」时删 |

⚠️ **不记「这个出口跑过号了」**（D12 已定）：
**出口可以被共用** —— 我们的出口是**按 email 派生的专用身份**，不是公用代理池的 IP
（公用池才是「同一出口连着注册一堆号 ⇒ 被批量回溯停用」那个风险的来源）。
⇒ **没有「已跑过号」的集合、没有排除表、没有 burned_exits 表。**
⇒ 代理分配器**不做排除**（§6.2）。

⚠️ **保留的约束只有一条**：**同号永远同出口**（identity 由 email 派生 ⇒ 天然一对一），
以及 **device_id 每号唯一** —— 这两条是「一号一身份」的全部内容。

### 4.8 入场（导入）

```go
// ImportRecord 是清单里的一行（**JSONL 格式**）。
//
// ⚠️ **两种记录可以混在同一个文件里**：
//   - 给了 password + totp_secret ⇒ 走**登录**流程拿 token
//   - 给了 access_token + refresh_token ⇒ **直接落库**，不登录
type ImportRecord struct {
    // Email 必填。
    Email string `json:"email"`
    // Password / TOTPSecret 给了就走登录流程。
    Password   string `json:"password"`
    TOTPSecret string `json:"totp_secret"`
    // AccessToken / RefreshToken 给了就直接落库（已经登录好的号）。
    AccessToken  string `json:"access_token"`
    RefreshToken string `json:"refresh_token"`
    // DeviceID / FingerprintID 给了就**复用这台设备**
    // （注册产物复用 ⇒ 「注册那台设备」= 「生图那台设备」）。
    DeviceID      string `json:"device_id"`
    FingerprintID int    `json:"fingerprint_id"`
    // ProxyURL / ProxyIdentity 手工指定的代理绑定（不填则向分配器要）。
    ProxyURL      string `json:"proxy_url"`
    ProxyIdentity string `json:"proxy_identity"`
}

// ImportOptions 是导入器的可调项。
type ImportOptions struct {
    // UUID 生成 device_id / session_id；nil = util.NewUUID。
    UUID func() string
    // Templates 指纹模板候选；nil = browserfp.Templates()。
    Templates []browserfp.Template
    // Login 登录函数；nil = **只落库不登录**（清单里已带 token 时用）。
    Login LoginFunc
    // Concurrency 登录并发。默认 2。
    Concurrency int
}

// LoginFunc 是一个账号的登录动作。
// 入参：ctx；email；password；totpSecret；dev —— 设备身份（指纹模板 id + device_id + session_id）。
// 出参：(TokenSet, error)。
type LoginFunc func(ctx context.Context, email, password, totpSecret string, dev DeviceSpec) (TokenSet, error)

// DeviceSpec 是一个账号的设备身份。
type DeviceSpec struct {
    FingerprintID int
    DeviceID      string
    SessionID     string
}

// ImportResult 是一次导入的结果。
type ImportResult struct {
    // Imported 成功写入的账号数。
    Imported int
    // IDs 写入的账号 id（按写入顺序）。
    IDs []int64
    // Failed 失败的行（**逐行独立，失败不中断整批**）。
    Failed []ImportFailure
}

// ImportFailure 是一行的失败原因。
type ImportFailure struct {
    Line   int    // 行号
    Email  string // ⚠️ 邮箱是凭据的一半 ⇒ 这里**只留脱敏形式**
    Reason string // 分类：登录失败 / MFA 失败 / 代理不可用 / 邮箱已存在 / 其它
}

// Importer 是清单导入器。
type Importer struct { /* ... */ }

func NewImporter(store Store, alloc ProxyAllocator, opts ImportOptions) *Importer

// Import 读清单并导入。
// 入参：ctx；r —— 清单来源（分隔符格式或 JSONL，**自动识别**）。
// 出参：(ImportResult, error) —— 整批级别的错误（清单读不了 / 解析不了）。
//
// ⚠️ **逐行独立** —— 一行失败不影响其它行（规格 §6.8）。
// ⚠️ 这与 gptrgtry 的 Importer 不同：它是「全批一个事务，任一条失败全批回滚」。
//    我们改成逐行提交 ⇒ 因为规格要求「失败只记这一行，不中断整批」。
func (im *Importer) Import(ctx context.Context, r io.Reader) (ImportResult, error)
```

⚠️ **清单解析的错误文本里绝不能有原始行内容** —— 一行里可能有 token。
⇒ 报错只给**行号 + 分类**，不给原文。

⚠️ **幂等**：同 email 重复导入 ⇒ `ErrEmailExists` ⇒ **默认跳过**（算失败但不是错误）。
「给死号换 token 复活」走**显式 `--reimport`**。

### 4.9 给 gateway 的接口

```go
// Pooler 是网关需要的账号池能力。
//
// ⚠️ **接口定义在 accountpool 里**（不是 gateway 里）——
//    这样 gateway 依赖 accountpool，而不是反过来。
//    搬过来的 gateway 里那个 `AccountPool` 接口可以直接删掉，改用这里的。
type Pooler interface {
    // Acquire 领用一个账号。
    Acquire(ctx context.Context, candidates []int64) (Lease, error)
    // AcquireN 一次领用 n 个账号。
    //
    // ⚠️ **不够就报错，不排队等待** —— 调用方是「拆 n 个子请求并行生图」，
    //    半途取不到号 ⇒ 前面已经生成了、整体还要报错 ⇒ 额度白烧。
    //    取号前先同步补一次货（和单号一样的规矩），补不上才报错。
    // ⚠️ **错误里要带上「当前可用几个」** —— 让调用方知道该降 n 重试。
    AcquireN(ctx context.Context, n int) ([]Lease, error)
    // Release 归还一个账号。
    Release(ctx context.Context, lease Lease, trigger Trigger, params Params) (Transition, error)
}
```

⚠️ **`AcquireN` 是 2026-12-04 新增的** —— 为了「先取 n 个号，后干活」（§4.12.5）。
⚠️ **`AcquireN` 与 `Acquire` 的语义差别**：单号取号是「取一个就用一个」；
`AcquireN` 是**全有或全无** —— 这是刻意的，因为调用方的契约是「等全部完成、全成功才 200」。

⚠️ **`Lease` 的类型变了**（gptrgtry 是 `pool.Lease{Account pool.Account}`，
我们是 `accountpool.Lease{Account accountpool.Snapshot, Client *imgapi.Client}`）
⇒ 搬过来的 gateway 里凡是 `lease.Account.X` 的地方要核一遍：
`lease.Account` 现在是 **`Snapshot`** 不是 `Account` ⇒ 字段名要对上（§4.2）。

### 4.10 使用示例（端到端）

```go
// ① 装配
store, err := accountpool.NewSQLiteStore(accountpool.SQLiteOptions{DSN: dsn})
pool, err := accountpool.NewPool(accountpool.PoolOptions{
    Store:        store,
    Concurrency:  8,
    QueueCap:     24,          // = 并发 × 3
    ForbiddenThreshold: 3,
})

// ② 启动（内部：启动复位 → 补货器 → 两个 worker → 巡检）
if err := pool.Start(ctx); err != nil { return err }
defer pool.Stop(ctx)

// ③ 装配网关（gateway 只认 Pooler 接口）
srv := gateway.New(gateway.Options{
    AccountPool: pool,          // ← 满足 accountpool.Pooler
    // ...
})
go srv.ListenAndServe()

// ④ 业务代码想手动摘一个号（控制台「禁用」）
pool.RemoveAccount(ctx, id)
```

---

## §4.11 身份档案库 `internal/identity`

> **这是「一号一 IP 一 指纹一 profile」这条契约的代码化。**
> 账号入场时分配一套身份，**注册 / 登录 / 刷 token / 生图 / 查额度**全部只用这一套，终身不变。
> **依赖**：`browserfp`（模板库）· `httpclient` · `auth` · `imgapi` —— 全是 L0。
> **不依赖 `accountpool`** —— 依赖方向不能反过来（§1.1 铁律三）。

### 4.11.1 模型

```go
package identity

// Identity 是一个账号的身份档案 —— 入场时分配，终身不变。
type Identity struct {
    // ProxyURL / ProxyIdentity 是出口绑定。
    // ⚠️ **identity 由 email 派生 ⇒ 同号永远同出口**（不是「一个出口只服务一个号」）。
    ProxyURL      string
    ProxyIdentity string

    // Template 是指纹模板 —— UA / 语言 / 时区 / 分辨率 / TLS 画像全在里面。
    Template browserfp.Template

    // DeviceID / SessionID 是设备标识（每号唯一，且两者**不同**）。
    DeviceID  string
    SessionID string
}

// Row 是 identity 从账号行里要的**那几个字段**。
//
// ⚠️ **刻意不 import accountpool** —— 身份档案只认字段，不认表。
//    accountpool.Account 天然满足它（转换一行的事）。
type Row struct {
    FingerprintID int
    DeviceID      string
    SessionID     string
    ProxyURL      string
    ProxyIdentity string
}

// Of 从账号行推出身份档案。
// 入参：row —— 账号行里的那几个字段。
// 出参：(Identity, error) —— 模板 id 不存在时返回错误（错误文本里**不带邮箱**）。
func Of(row Row) (Identity, error)
```

### 4.11.2 三个客户端工厂

```go
// Client 按身份档案造一个 HTTP client（uTLS 画像 + 代理 + cookie jar）。
// 入参：i —— 身份档案。
// 出参：(*httpclient.Client, error)。
//
// ⚠️ **一个 client 只服务一个账号** —— cookie jar 是账号态，混用就是串号。
// ⚠️ **代理断言**：造完必须校验 `GetProxy() == 期望值` ——
//    代理地址写错会**静默直连**，那样「一号一身份（同号永远同出口）」的前提就破了而表面看着正常。
func (i Identity) Client() (*httpclient.Client, error)

// AuthClient 按身份档案造一个 auth 域客户端（登录 / 注册 / 刷 token 共用）。
// 入参：i。
// 出参：(*auth.Client, error)。
//
// ⚠️ **UA / 语言 / 时区全部来自模板** —— 不许用 auth 自己的默认值
//    （默认是另一套 UA + 另一套语言/时区 ⇒ 那是**另一台设备**）。
func (i Identity) AuthClient() (*auth.Client, error)

// ImageClient 按身份档案造一个生图客户端。
// 入参：i。
// 出参：(*imgapi.Client, error)。
func (i Identity) ImageClient() (*imgapi.Client, error)
```

⚠️ **三个工厂在同一个地方、用同一套参数** ⇒ 「登录用的浏览器」和「生图用的浏览器」**必然是同一个**
⇒ 身份不一致是**结构上不可能**，不是靠记得传对参数。

### 4.11.3 模板库要加的字段

```go
// browserfp.Template 要加一个字段：
type Template struct {
    ID   int
    Name string
    UA   string
    Timezone string
    // ⚠️ **新增**：TLS 画像 —— 模板 → uTLS profile 的映射。
    //    一个模板 = 一整套身份（UA + 语言 + 时区 + 分辨率 + TLS 画像）⇒
    //    将来加新版本模板时**只加模板、不改代码**。
    TLSProfile TLSProfile
    Profile Profile
}

// TLSProfile 是模板对应的 TLS 画像。
type TLSProfile string

const (
    // TLSProfileChrome146 是 v1 唯一使用的画像。
    TLSProfileChrome146 TLSProfile = "chrome_146"
)
```

⚠️ **v1 全部模板的 UA 版本统一到 146**（D10）——
**UA 里写的 Chrome 版本必须等于 TLS 画像对应的版本**，否则上游做一致性检测时看得见。
⚠️ **模板改名**：`win-chrome146-1920x1080-en-US` 这样。
⚠️ **12 个模板全保留** —— 差异维度（平台 / 时区 / 语言 / 分辨率）一个不少。
⚠️ **模板库 append-only**（规格 §3.1 铁律二）：改一条 = 新增一条新 id。

### 4.11.4 身份档案的落地流程

```
清单一行
  → 分配出口（多源有序：ipv6 → resin → file）⇒ Binding{URL, Identity}
  → 分配指纹模板（轮询）+ 生成唯一 device_id（+ session_id，≠ device_id）
  → **组装 identity.Identity**
  → 用它登录（identity.AuthClient()）⇒ access_token + refresh_token + expires_in
  → 落库（账号行存 fingerprint_id / device_id / session_id / proxy_url / proxy_identity
        + token + 三个过期时刻）
  → 之后**所有环节都从账号行推 identity.Identity**
```

⚠️ **注册（`register`）也必须用同一个 identity** ——
注册产物（device_id + 指纹模板 id）落进注册清单，导入时复用
⇒ 「注册那台设备」和「生图那台设备」是**同一台**（规格 §5.2）。
⚠️ **续期也必须用同一个 identity** —— 续期是**换 token**，不是换设备。
⚠️ **查额度也必须用同一个 identity** —— 否则同一个号在两个 IP 上活动。

### 4.11.5 使用示例

```go
// 从账号行推身份档案
idn, err := identity.Of(identity.Row{
    FingerprintID: acc.FingerprintID,
    DeviceID:      acc.DeviceID,
    SessionID:     acc.SessionID,
    ProxyURL:      acc.ProxyURL,
    ProxyIdentity: acc.ProxyIdentity,
})

// 生图客户端（池子装载账号时建一次，跟着快照走）
cli, err := idn.ImageClient()

// 续期客户端（续期 worker 用）
authCli, err := idn.AuthClient()
```

---
---

## §4.12 生图编排 `internal/imgjob`

> **定位**：把「一次 HTTP 生图调用」变成「n 个并行子请求」，并保证**全成功才 200**。
> **依赖**：`accountpool`（取号/归还）· `refimage`（参考图）· `imgurl`（签 URL）· L0 的 `imgapi`。
> **不依赖** `gateway` —— gateway 只是调用它。

⚠️ **这个库是 2026-12-04 新增的** —— 支撑「参考图 + n 张 + 返回可下载 URL」这条链路。

### 4.12.1 模型

```go
package imgjob

// Format 是响应形态（对应 OpenAI 的 response_format）。
type Format string

const (
    FormatB64 Format = "b64_json"
    FormatURL Format = "url"
)

// Raw 是「从 HTTP 请求里解析出来、还没校验」的参数。
type Raw struct {
    Model          string
    Prompt         string
    Count          int
    Size           string
    Quality        string
    ResponseFormat string
    Stream         bool
    // Refs 是 multipart 落盘后的参考图（**还没有**校验过）。
    Refs []refimage.Image
    // RefURLs 是调用方给的远程图片 URL —— **v1 一律拒绝**（§4.13.6）。
    RefURLs []string
}

// Request 是**校验通过**的请求。
type Request struct {
    RequestID string    // 一次调用的 id（UUID）⇒ n 个子请求共用（O8 口径）
    TokenID   int64     // 调用方（★ 会话归属校验用 ⇒ 写进 upstream_files.api_key_id）
    SessionID string    // ★ 我们自己的批次 id（受理时生成）⇒ 写进 upstream_files.session_id
                         //   ⚠️ **不是上游的 conversation_id**（n 个子请求 ⇒ n 个上游会话）
    Prompt    string
    Model     string    // 已归一：gpt-image-2
    Count     int       // n（已按形态限过上限）
    Size      string    // 已归一："" | 1024x1024 | 1024x1536 | 1536x1024
    Quality   string    // 原样带下来（v1 **忽略**，见 §4.12.2）
    Format    Format
    RefImages []refimage.Image
    CreatedAt time.Time
}

// Result 是一个子请求的结果。
type Result struct {
    B64            string // FormatB64：base64（**无换行**）
    URL            string // FormatURL：**我们自己签的**下载 URL
    FileID         string // 上游资产 id（记账用）
    ConversationID string // 上游会话 id（**下载上游文件时要用**）
    RevisedPrompt  string
}

// Response 是聚合后的响应体。
type Response struct {
    Created   int64
    SessionID string  // ★ 对外的批次 id（响应头 + 响应体都带，见 §4.12.7）
    Data      []Result
    Usage     Usage
}

// CacheMode 决定「上游的生成图要不要缓存」。
//
// ⚠️⚠️ **url 模式必须缓存** —— 我们签的 URL 是回上游取字节的；
//    不缓存 ⇒ 那个 URL 立刻失效 ⇒ **契约破了**（调用方拿到打不开的链接）。
// ⇒ 所以这个开关实际决定的是：**b64 模式要不要也缓存**。
type CacheMode string

const (
    // CacheModeURL（默认）= **只有 url 模式缓存**；
    // b64 模式生成结束就删、**不入 DB**。
    CacheModeURL CacheMode = "url"
    // CacheModeAll = 两种模式都缓存 ⇒ b64 模式也能用会话 ID 找回（重新签 URL）。
    CacheModeAll CacheMode = "all"
)

// ⚠️ **没有独立的「会话表」** —— 会话就是 **`upstream_files` 里 `session_id` 相同的那一组行**
//    （§4.13.5）：一次生成 ⇒ n 行共享一个 `session_id`。
// ⇒ 查会话 = 一条 SQL；会话的元数据（created_at / expires_at / n / 归属）**从那 n 行聚合出来**
//    （created_at 取 min、expires_at 取 min、行数 = n、归属取任一行的 api_key_id）。
// ⇒ **不存会话表 ⇒ 也不需要 SessionStore 接口** —— 读写都落在 Ledger 上。
```

### 4.12.2 参数校验 `Validate`

```go
// Limits 是对外契约的数值限制。
type Limits struct {
    MaxCountB64 int   // 4  —— b64 模式：响应体 + 内存峰值的上界
    MaxCountURL int   // 10 —— url 模式：响应体恒定小
    MaxRefs     int   // 2  —— 上游 prepare_image_upload_ids 的硬上限
    MaxRefBytes int64 // 10 MiB
    MaxRefEdge  int   // 4096
}

// Err 是**对外**错误（带 HTTP 码）。
type Err struct {
    Status  int
    Code    string
    Message string
}
func (e *Err) Error() string

// Validate 校验并归一参数。
// 入参：raw —— 解析出来的参数；lim —— 限制。
// 出参：(*Request, error)
//   - prompt 为空 ⇒ 400
//   - n 越界 ⇒ 400（b64 模式 >4 / url 模式 >10）
//   - 参考图数量越界 ⇒ 400（>2）
//   - 参考图太大 ⇒ 413
//   - 参考图 mime/像素不合规 ⇒ 400（**由 refimage 的校验器报**）
//   - 传了 v1 不支持的参数 ⇒ 400（§4.12.3）
func Validate(raw Raw, lim Limits) (*Request, error)
```

⚠️ **不支持的参数一律 400，不静默忽略**（`mask` / `stream` / `input_fidelity` / `background` /
`output_format` / `output_compression` / `partial_images`）——
**假装支持比报错更糟**：调用方会以为遮罩生效了。
⚠️ **例外：`size` 与 `quality` 接受但忽略**（见 §4.12.3）。

### 4.12.3 参数契约表（**对外行为的唯一真相**）

| 参数 | 我们做什么 | 依据 |
|---|---|---|
| `prompt` | 必填，空 ⇒ 400 | — |
| `model` | 接受 `gpt-image-1` / `gpt-image-2` / `auto` / 空 ⇒ 归一到 `gpt-image-2`；**其它 ⇒ 400** | 拼错要暴露，不能静默当默认 |
| `n` | **按形态区分**：b64_json ≤ **4**、url ≤ **10**（§4.12.4） | 响应体 / 内存峰值 |
| `size` | **实现**：→ 上游 `aspect_ratio`（§4.12.3.1） | 上游**原生支持** `metadata.image_generation_settings.aspect_ratio`（抓包实证） |
| `quality` | **实现**：提示词软实现（§4.12.3.2） | 上游没有 quality 参数 ⇒ 只能塞进提示词（抄 chatgpt2api） |
| `response_format` | `b64_json`（默认）/ `url`；其它 ⇒ 400 | — |
| `image`（edits） | 必填，**1–2 张** | 上游 `prepare_image_upload_ids` 硬上限 |
| `image_url`（远程引用） | **实现**：**服务端代理拉取**（§4.13.6） | 拉下来后与 multipart **同一条管线**（落盘 → 校验 → 上传 → 拿 file_id） |
| `mask` / `stream` / `input_fidelity` / `background` / `output_format` / `output_compression` / `partial_images` | **400** | 上游一个都没有，**假装支持比报错更糟** |

⚠️ **`X-Gptimg2-Ignored-Params` 这个回显头现在没有内容了** —— `size` / `quality` / `image_url`
都已**实现**，其余不支持的参数一律 **400** ⇒ **没有任何参数被「接受并忽略」**。

#### 4.12.3.1 `size` → `aspect_ratio`（上游**原生**支持）

上游的 `image_generation_settings` 放在**消息的 `metadata`** 里（抓包实证）：

```json
"metadata": {
  "image_generation_settings": {
    "aspect_ratio": "1:1",
    "image_count": 1
  }
}
```

⚠️ **未选宽高时**上游**不传**这个字段（抓包实证）⇒ `size` 为空 / `auto` ⇒ **整个字段不出现**。

**映射算法**（抄 chatgpt2api）：把 `宽x高` 解析成比例，在候选集里挑**最接近**的一个：

```go
// AspectRatios 是上游认的宽高比候选。
// ⚠️ **取值未逐一实测** —— 抄 chatgpt2api 的集合，实测后校准。
var AspectRatios = []struct {
    Label string
    Value float64
}{
    {"1:1", 1},
    {"4:3", 4.0 / 3},
    {"3:4", 3.0 / 4},
    {"16:9", 16.0 / 9},
    {"9:16", 9.0 / 16},
}

// AspectRatioFor 把 "1536x1024" 映射成最近的 aspect_ratio。
// 入参：size —— "WxH"（空 ⇒ ""，表示不设）。
// 出参：label —— 候选标签；空串 ⇒ **不设 image_generation_settings**。
//
// ⚠️ **方向必须保持** —— 宽 > 高 只能挑横的（4:3 / 16:9），高 > 宽 只能挑竖的（3:4 / 9:16）。
//    「最接近」按 |log(ratio / candidate)| 最小 ⇒ 1024x1536(2:3) → 3:4（竖 ✓）、
//    1536x1024(3:2) → 4:3（横 ✓）。
func AspectRatioFor(size string) string
```

⚠️ **`image_count` 恒为 1** —— 上游一次只生成一张 ⇒ `n` 必须拆成 n 个子请求（§4.12.5）。

#### 4.12.3.2 `quality` → 提示词软实现（上游**没有**这个参数）

上游没有 quality 参数 ⇒ 唯一的办法是**把它写进提示词**（抄 chatgpt2api）：

```go
// QualityHint 是塞进提示词的质量指令（**可配置** —— 不同语言的模型效果不同）。
// ⚠️ **这是软实现** —— 真的把 quality 提升了吗？**未实测**，v1 验收时对比一下。
const QualityHint = "请将图片质量设为 %s。"

// ApplyQuality 把 quality 拼到提示词后面。
// 入参：prompt；quality —— "auto" / "low" / "medium" / "high" / ""。
// 出参：string —— quality 为空或 "auto" ⇒ **原样返回**（不污染提示词）。
func ApplyQuality(prompt, quality string) string
```

⚠️ **这是「软实现」不是「真实现」** —— 上游并没有 quality 开关。
⚠️ **它会改变提示词** ⇒ 影响出图内容（模型可能把这句话理解成画面元素）。
⇒ 因此：**只在 `quality` 明确不是 `auto` 时才拼**（`auto` 是默认值 ⇒ 绝大多数请求不受影响）。
⚠️ **文案做成可配置** —— 中文 / 英文哪个更有效，v1 验收时实测校准。

#### 4.12.3.3 `image_url`（远程参考图）→ **服务端代理拉取**

调用方给一个 `https://…/a.png` ⇒ **我们拉下来**，落临时文件，**之后与 multipart 完全同一条管线**：

```
image_url（远程）
  → ① **走我们的代理**拉取（httpclient + 该账号的身份）
  → ② SSRF 防护（§4.13.6）：只允许 http/https · 禁私网/环回/链路本地 · 禁跟随重定向 · 限大小 · 限超时
  → ③ 落临时文件 + **走同样四道闸**（10 MiB / mime / 4096 px / 数量）
  → ④ 上传上游 ⇒ 拿到 file_id ⇒ 这个资产在我们系统里**由我们签发的 URL 寻址**（§4.14）
```

⇒ **和 multipart 的差别只有「字节从哪来」**，后面全是同一条路。

⚠️ **必须带 SSRF 防护**（§4.13.6 逐条列了）—— 这是本条唯一的额外风险。

### 4.12.4 `n` 的上限：按形态区分

| 形态 | 上限 | 理由 |
|---|---|---|
| `b64_json` | **4** | 4 张 1024² PNG ≈ 1.4MB × 4 ⇒ base64 后 **~7.6MB 响应**；下载时原始字节 + base64 两份 ⇒ **~14MB 内存/请求**。n=10 ⇒ ~19MB 响应 + ~35MB 内存 ⇒ 单个请求就能打爆 |
| `url` | **10** | 响应体恒定小（~1KB）。**收益**：把生图**摊薄到更多账号** —— 池里 50 个号各剩 1 张时，不拆分一个号最多出 1 张，拆分能出 50 张 |

⚠️ **纠正一个容易搞反的推论**：n 大**不会**加剧**单账号**的云存储压力 ——
限额是**按账号**算的，而 n 个子请求分给 n 个**不同**账号 ⇒ 每个账号只多 m 张参考图 + 1 张生成图。
⇒ **拆到多账号对存储是加分项，不是减分项。**

⚠️ **受理时的准入**：**`n > 有剩余额度的账号数` ⇒ 直接 503，不受理**（§4.12.5 的「先取 n 个号」）。
否则会出现「生成了 3 张、整体报错、3 个号的额度白烧、调用方一张拿不到」。

### 4.12.5 Runner：先取号、后干活

```go
// Pooler 是 imgjob 需要的取号能力。
//
// ⚠️ **接口定义在消费方**（这里），accountpool.Pool 实现它 ——
//    依赖方向 L1 → L1，不产生新的一层。
type Pooler interface {
    // AcquireN 一次取 n 个号。
    AcquireN(ctx context.Context, n int) ([]accountpool.Lease, error)
    // Release 归还一个号（trigger/params 按结果定）。
    Release(ctx context.Context, lease accountpool.Lease, trigger accountpool.Trigger, params accountpool.Params) (accountpool.Transition, error)
}

// Runner 跑一次生图调用。
type Runner struct { /* ... */ }

// NewRunner 造 Runner。
func NewRunner(pool Pooler, uploader *refimage.Uploader, signer *imgurl.Signer, opts RunnerOptions) *Runner

// Run 跑一次调用。
// 入参：ctx；req —— 校验通过的请求。
// 出参：(*Response, error)
//   - n 个子请求**并行**；**等全部完成**；
//   - 全部成功 ⇒ 返回聚合结果（200）；
//   - 有失败 ⇒ 返回**第一个**失败的错误（对外仍是标准错误体），
//     **已成功的那几张照样如实记账**（额度确实消耗了 ⇒ 账实相符）。
func (r *Runner) Run(ctx context.Context, req *Request) (*Response, error)
```

**`Run` 的流程（顺序是硬的）**：

```
① leases, err := pool.AcquireN(ctx, req.Count)
   └─ err ⇒ 503 + Retry-After
      ⚠️ **一个上游调用都没发生** —— 这是「先取号」的全部意义：
         若每个子请求各自取号，第 3 个取不到时前 2 个可能已经生成了
         ⇒ 额度白烧 + 整体报错 + 调用方一张拿不到。

② 起 req.Count 个 goroutine，每个拿一个 lease（**并行**）：
   ②a 上传参考图  → uploader.Upload(ctx, lease.Account.ID, lease.Client, img)
        ├─ 有参考图 ⇒ 每个子请求都要**自己传一遍**（file_id 是账号态，别的账号用不了）
        │  ⇒ **n × m 次上传**（n 个子请求 × m 张参考图）
        └─ 失败 ⇒ 该子请求失败（**不重试**：上游 422 不会因为换号变好）
   ②b 生图        → lease.Client.Generate(ctx, ...)
   ②c 记账        → upstream_files（image_type='download'）+ usage_records
   ②d 删会话      → DELETE /backend-api/conversation/id/{conversation_id}
   ②e 删上传的参考图 → DELETE 上游文件（image_type='upload'，**同步到之后立刻删**）
   ②f 归还        → pool.Release(lease, trigger, params)
        ⚠️ ②d / ②e / ②f **无论成败都要做**（defer）——
           崩了会漏删 ⇒ 上游云存储被占满 ⇒ 「号活着但生不了图」

③ 等全部完成（WaitGroup）
④ 有失败 ⇒ 返回第一个失败的错误（**已成功的照样记账**）
⑤ 全部成功 ⇒ url 模式给每个结果签一个 URL（imgurl.Signer）
```

⚠️ **`AcquireN` 的语义**（accountpool 侧，§4.5.2）：
一次要 n 个号，**不够就报错**（不排队等待）。
取号前先**同步补一次货**（和单号取号一样的规矩），补不上才报错。
⇒ 错误里要带上「当前可用 N 个」，让调用方知道该降 `n` 重试。

### 4.12.6 使用示例

```go
// gateway 侧
raw, err := parseRequest(c)                 // 按 Content-Type 分派（JSON / multipart）
if err != nil { return err }

req, err := imgjob.Validate(raw, lim)        // 校验 + 归一
if err != nil { return err }                 // *Err ⇒ 400 / 413

resp, err := runner.Run(c.Request.Context(), req)
if err != nil { return err }                 // *Err ⇒ 502 / 503

c.JSON(http.StatusOK, resp)
```

### 4.12.7 会话（批次）ID 与「事后找回这组图片」

> **需求（2026-12-04）**：返回结果时**在响应头带上这次生成的会话 ID**；
> 用户之后**凭会话 ID 还能拿回这组图片**（图片缓存 1h 或 24h）。

#### ⚠️ 对外的「会话 ID」**必须是我们自己的批次 ID**，不是上游的 `conversation_id`

n 个子请求分给 **n 个账号** ⇒ 每个子请求有自己的上游 `conversation_id`
⇒ **上游那 n 个 ID 里任何一个都只对应 1 张图，拿不回「这组」**。

⇒ 我们对外发**一个批次 ID**（`session_id`），**它就写在那 n 行的 `upstream_files.session_id` 上**：

```
响应头  X-Gptimg2-Session-Id: <session_id>     ← 用户拿这个
响应体  { "session_id": "...", "data": [...] } ← 同一个值（方便，客户端可忽略）
```

⚠️ **必须加 `Access-Control-Expose-Headers: X-Gptimg2-Session-Id`** ——
否则浏览器端的 JS **读不到**这个响应头。

#### ⚠️ **不建独立的会话表** —— 会话就是「`session_id` 相同的那一组行」

| 想要的 | 怎么从一张表得到 |
|---|---|
| 会话存在吗 | `SELECT … WHERE session_id = ? LIMIT 1` |
| 这组有哪几张图 | `WHERE session_id = ? AND image_type='download' AND deleted_at IS NULL` |
| 会话的创建时间 | `MIN(created_at)` |
| 会话的到期时间 | `MIN(expires_at)` |
| 会话归属哪个 key | 任一行的 `api_key_id`（n 行同一个值） |
| 会话有几张图 | `COUNT(*)` |

⇒ **一张表、三个索引、一条 SQL** —— 没有第二张表，也没有两张表同步的问题。

#### 找回端点

```
GET /v1/sessions/{session_id}
  ① API Key 鉴权（★ 必须 —— 会话 ID 不是凭证，别让它变成凭证）
  ② 查 upstream_files：session_id = ? AND image_type='download' AND deleted_at IS NULL
     ⇒ 一行都没有 ⇒ 404
  ③ ★ 校验归属：行上的 api_key_id != 当前 key ⇒ 404（不泄露存在性）
  ④ 已过期（MIN(expires_at) <= now）⇒ 410 Gone
  ⑤ 逐个签 URL（ttl = min(url_ttl, expires_at - now)）⇒ 返回
```

```json
{ "object": "list", "session_id": "…", "created_at": 1730000000, "expires_at": 1730086400,
  "data": [ { "url": "https://host/v1/files/<token>" } ] }
```

⚠️ **重新签 URL，不重新下载上游** ⇒ 找回是**一次 DB 查询 + 一次 HMAC** ⇒ 很便宜。
⚠️ **顺序：归属 → 过期** —— 归属不符一律 404 ⇒ 不会泄露「这个 session 存在过」。

#### 缓存开关（`CacheMode`）

| `cache_mode` | `url` 模式 | `b64_json` 模式 |
|---|---|---|
| `"url"`（默认） | **缓存**（`expires_at = created_at + retention`）⇒ 签的 URL 有效 | **不缓存** ⇒ `expires_at = created_at`（生成完就删） |
| `"all"` | 缓存 | **也缓存** ⇒ 也能用会话 ID 找回（重新签 URL） |

⚠️⚠️ **不提供 `"none"`** —— url 模式不缓存 ⇒ 我们签的 URL 立刻失效
⇒ **等于给调用方一个打不开的链接** ⇒ 契约破了。
⇒ 所以「是否缓存」这个开关的落点是 **b64 模式要不要也缓存**。

⚠️ **b64 模式「不入 DB」只能是「`session_id` 留空 + `expires_at = created_at`」**，不是「完全不记」——
**删除要 `library_file_id`，不记账就删不掉** ⇒ 文件会一直占着账号的 500MB。
（⇒ 除非上游的 `DELETE /conversation/id/{id}` 会连带删附件 —— **待实测 U11**。）

⚠️ **b64 且不缓存 ⇒ 响应头不给 `X-Gptimg2-Session-Id`** ——
没有可找回的东西，给一个查不到的头只会让调用方困惑。


## §4.13 参考图 `internal/refimage` · 图片头 `internal/imagesize`

> **定位**：参考图的**校验 → 落盘 → 上传上游 → 记账 → 清理**整条链路。
> **依赖**：`imagesize`（纯解析）· L0 的 `imgapi`（上游三步）。
> **不依赖** `accountpool`（只认「一个账号 id + 一个造好的客户端」）。

### 4.13.1 `internal/imagesize` —— 只读文件头

```go
// Package imagesize 只读图片文件头，解析出宽高与类型。
//
// ⚠️ **只读文件头，不解码整张图** —— 内存占用与图片大小无关。
// ⚠️ **零依赖**（只用标准库）—— 连 image/jpeg 都不用（那会解码整张图）。
// ⚠️ **不用 golang.org/x/image** —— 那是完整解码器，我们要的只是头。
package imagesize

// Type 是我们支持的图片类型。
type Type string

const (
    TypePNG  Type = "image/png"
    TypeJPEG Type = "image/jpeg"
    TypeWebP Type = "image/webp"
)

// Info 是一张图片的头部信息。
type Info struct {
    Type   Type
    Width  int
    Height int
}

// Probe 读文件头，解析类型与宽高。
// 入参：path —— 本地文件路径；limit —— 最多读多少字节的头（0 ⇒ 默认 64 KiB）。
// 出参：(Info, error)
//   - 不认识的类型 / 头损坏 ⇒ 错误（**错误文本里带文件名，不带文件内容**）。
func Probe(path string, limit int64) (Info, error)

// ProbeBytes 从内存里的头部字节解析。
func ProbeBytes(head []byte) (Info, error)
```

**三个格式的头部解析**（实现要点）：

| 格式 | 判别 | 宽高在哪 |
|---|---|---|
| PNG | 8 字节签名 `89 50 4E 47 0D 0A 1A 0A` | `IHDR` 块：偏移 16 起 4 字节宽、20 起 4 字节高（**大端**） |
| JPEG | `FF D8` | 逐段跳 marker，遇 `SOF0..SOF15`（除 `C4 C8 CC`）⇒ 段内偏移 5 起 2 字节高、7 起 2 字节宽（**大端**） |
| WEBP | `RIFF....WEBP` | 看首个 chunk：`VP8X` ⇒ 偏移 4/7 各 3 字节小端（宽-1 / 高-1）；`VP8 ` ⇒ 偏移 6/8 各 2 字节小端（`& 0x3FFF`）；`VP8L` ⇒ 偏移 1 起 4 字节小端位域（宽-1 在低 14 位、高-1 在次 14 位） |

⚠️ **JPEG 要按段跳，不能只搜 `FF Cx`** —— 文件里可能夹着 `FF Dx` 之类；
每段的长度是 2 字节大端，段头 2 字节 ⇒ 跳 `2 + len`。

### 4.13.2 `internal/refimage` —— 模型

```go
package refimage

// Limits 是参考图的准入限制（值由配置来，§4.13.5）。
type Limits struct {
    MaxCount   int                 // 2
    MaxBytes   int64               // 10 MiB
    MaxEdge    int                 // 4096
    AllowTypes []imagesize.Type    // png / jpeg / webp
}

// Image 是一张参考图（**本地临时文件** + 头部信息）。
type Image struct {
    Path   string      // 临时文件路径
    Name   string      // 原始文件名
    Mime   string      // 实测出来的 mime（不看调用方说的）
    Bytes  int64
    Width  int
    Height int
}

// Uploaded 是上传到上游后拿到的引用。
type Uploaded struct {
    FileID         string
    ConversationID string
    Width          int
    Height         int
    Bytes          int64
    Mime           string
}

// 账本行的两态。
const (
    // StateReserved = **已经拿到 file_id，但字节还没传完**（崩在上传步 2/3 ⇒ 仍有 file_id 可删）。
    StateReserved = "reserved"
    // StateReady = **字节传完**（上传步 3 成功 / 生图成功）。
    StateReady = "ready"
)

// UpstreamFile 是账本的一行（**表结构见 §4.13.5，唯一真相**）。
type UpstreamFile struct {
    AccountID      int64
    FileID         string  // ⚠️ **裸 id**（不带 sediment://）—— 要对上清单的 file_id
    ConversationID string
    ImageType      string  // 'upload' | 'download'
    State          string  // StateReserved | StateReady
    FileSizeBytes  int64   // ⚠️ = 上游的 file_size_bytes（§4.13.7 ③）
    CreatedAt      time.Time
    ExpiresAt      time.Time // ⚠️ **该删的时刻**（缓存维度）
    APIKeyID       int64     // ⚠️ 归属（会话找回要校验）
    SessionID      string    // ⚠️ 我们自己的批次 id（会话维度）
    // ↓ 下面四个**只有同步之后才有**（删除要用它们，§4.13.5）
    LibraryFileID     string
    ParentDirectoryID string
    FileName          string
    MimeType          string
    SyncedAt          time.Time
}

// Ledger 是上游资产账本。
//
// ⚠️ **接口定义在消费方** —— accountpool.Store 实现它。
type Ledger interface {
    // RecordUpstreamFile 记一条上游资产。
    //
    // ⚠️⚠️ **必须在「拿到 file_id 的那一刻」调，不是「三步走完之后」** ——
    //    步 1 之后上游那边**文件对象已经存在、已经占配额**了；
    //    崩在步 2（传字节，可能传很久）⇒ 我们手里已有 file_id ⇒ 能删。
    //    晚记 ⇒ 那个文件**永远找不到、永远删不掉** ⇒ 白占账号的 500MB。
    //
    // 入参：ctx；rec —— 上游资产（file_id 必填）。
    // 出参：error —— **记不上就直接让上传失败**（宁可这次失败，也不能丢账）。
    RecordUpstreamFile(ctx context.Context, rec UpstreamFile) error

    // UpsertUpstreamFile 同步清单时补字段（按 (account_id, file_id) 覆盖）。
    UpsertUpstreamFile(ctx context.Context, rec UpstreamFile) error

    // MarkUpstreamFileDeleted 标记已删。
    MarkUpstreamFileDeleted(ctx context.Context, accountID int64, fileID string, at time.Time) error

    // ★ ListUpstreamFiles 按维度查（**三个维度都靠它**，§4.13.5）。
    //
    // 入参：ctx；f —— 过滤条件（零值 = 不限）。
    // 出参：([]UpstreamFile, error) —— 命中的行。
    //
    // ⚠️ **这是「一张表覆盖账号 / 会话 / 缓存时间」的入口**：
    //   - 账号维度   f.AccountID = x
    //   - 会话维度   f.SessionID = s
    //   - 缓存维度   f.OnlyExpired = true（expires_at <= now 且还没删）
    ListUpstreamFiles(ctx context.Context, f FileFilter) ([]UpstreamFile, error)

    // ★ MarkUpstreamFilesDeleted 批量标记已删（批量删除后逐条落状态）。
    MarkUpstreamFilesDeleted(ctx context.Context, files []UpstreamFile, at time.Time) error
}

// FileFilter 是查上游资产的条件（**零值 = 不限**）。
type FileFilter struct {
    AccountID   int64  // 账号维度
    SessionID   string // 会话维度
    ImageType   string // 'upload' | 'download'
    APIKeyID    int64  // 归属
    OnlyLive    bool   // 只要没删的
    OnlyExpired bool   // 只要 expires_at <= now 的（该删了）
    Limit       int    // 0 = 不限
}
```

### 4.13.3 落盘与校验

```go
// UploadedFile 是「一个上传的文件」的抽象（multipart 的 *multipart.FileHeader 的薄包装）。
type UploadedFile struct {
    Name string
    Size int64
    Mime string          // 调用方声称的（**不可信**）
    Open func() (io.ReadCloser, error)
}

// Saver 负责把参考图落到临时目录并校验。
type Saver struct { /* ... */ }

// NewSaver 造 Saver。
// 入参：root —— 临时目录根（`data/uploads`）；lim —— 限制。
func NewSaver(root string, lim Limits) *Saver

// SaveAll 把若干张参考图落到临时目录并校验。
// 入参：ctx；reqID —— 请求 id（决定子目录）；files —— 上传的文件。
// 出参：([]Image, error)
//   - 数量 > MaxCount ⇒ 400
//   - 单张 > MaxBytes ⇒ **413**
//   - mime 不在白名单 ⇒ 400
//   - 宽或高 > MaxEdge ⇒ 400
//   - 文件头解析不出来 ⇒ 400
//
// ⚠️ **必须落盘，不能只留内存** —— 上游步 1 要**精确的 file_size**（不是调用方声称的 size），
//    而且步 2 是单次 Put Blob（**不分块**）⇒ 字节要能重读（上传失败要重传）。
// ⚠️ **mime 以实测为准** —— 调用方说的 Content-Type 不可信，
//    用 imagesize.Probe 的结果覆盖（顺手也就拒掉了「改了扩展名的假 PNG」）。
func (s *Saver) SaveAll(ctx context.Context, reqID string, files []UploadedFile) ([]Image, error)

// Cleanup 删掉本次请求的临时目录。
// 入参：ctx；dir —— SaveAll 用的子目录。
// 出参：error —— 删不掉只记日志，**不影响响应**。
func (s *Saver) Cleanup(ctx context.Context, dir string) error
```

**临时文件的生命周期**：

```
请求线程
  ├─ 受理：SaveAll → data/uploads/<request_id>/<idx>.<ext>
  ├─ n 个子请求**并发读**这批文件（**只读** ⇒ 安全）
  ├─ 全部子请求结束（成功 / 失败 / 客户端断开）⇒ defer Cleanup
  └─ ⚠️ 客户端断开 ⇒ ctx 取消 ⇒ 子请求中断 ⇒ defer 仍然执行 ⇒ 文件不泄漏

⚠️ **临时目录在 `data/` 下，必须在 `.gitignore` 里** ——
   里面是**凭据相邻物**（用户上传的图片）。
⚠️ **进程崩了会留下孤儿** —— 启动时清一遍 `data/uploads/`（按 mtime 超过 1h 的）。
```

### 4.13.4 上传上游（**三步**）

```go
// Uploader 用一个账号的身份把参考图传到上游。
type Uploader struct { /* ... */ }

// NewUploader 造 Uploader。
func NewUploader(lim Limits, opts UploaderOptions) *Uploader

// Upload 把一张本地参考图传到上游（**走三步**）。
// 入参：ctx；accountID —— 拥有它的账号；client —— 该账号的生图客户端
//        （**带代理 + uTLS + 指纹**，由 identity 造）；img —— 本地图片。
// 出参：(Uploaded, error) —— 三步任一步失败 ⇒ 错误。
//
// ⚠️ **必须用该账号自己的身份** —— file_id 是**账号态**，别的账号用不了
//    ⇒ n 个子请求 ⇒ n × m 次上传（§4.12.5）。
// ⚠️⚠️ **记账在「步 1 返回 file_id 的那一刻」，不是「三步走完」** ——
//    步 1 之后上游那边**文件对象已经存在、已经占配额**了。
//    崩在步 2（传字节，可能传很久）⇒ 我们手里已经有 file_id ⇒ 能删。
//    晚记 ⇒ 那个文件**永远找不到、永远删不掉** ⇒ 白占账号的 500MB。
//    ⇒ 账本两态：reserved（拿到 file_id，字节未传完）/ ready（上传完成）。
func (u *Uploader) Upload(ctx context.Context, accountID int64, client *imgapi.Client, img Image) (Uploaded, error)
```

**三步的精确形态**（上游实证）：

| 步 | 端点 | 内容 |
|---|---|---|
| 1 | `POST /backend-api/files` | JSON：`{"file_name":"input.png","file_size":12345,"use_case":"multimodal","width":1024,"height":768}` ⇒ `{"file_id":"file_xxx","upload_url":"https://…"}` |
| 2 | `PUT upload_url` | **裸字节**（从本地文件流式读）；头：`Content-Type: <实测 mime>`、`x-ms-blob-type: BlockBlob`、`x-ms-version: 2020-04-08`、`Origin: https://chatgpt.com`、`Referer: https://chatgpt.com/`、`User-Agent: <模板 UA>` |
| 3 | `POST /backend-api/files/{file_id}/uploaded` | body `{}` |

⚠️ **步 1 的 body 只有五个字段**（`file_name` / `file_size` / `use_case` / `width` / `height`）——
**不要多发** `mime_type` / `store_in_library` / `library_persistence_mode`（未经实证的字段）。
⚠️ **`file_size` 必须是精确字节数** ⇒ 这就是「必须落盘」的原因。
⚠️ **步 2 要用同一个客户端**（同一代理 / 同一指纹）—— 中途换身份就是「同一次上传用了两台设备」。

**引用（生图请求体里怎么用它）**：

```json
{
  "content_type": "multimodal_text",
  "parts": [
    { "content_type": "image_asset_pointer", "asset_pointer": "sediment://file_xxx",
      "width": 1024, "height": 768, "size_bytes": 12345 },
    { "content_type": "text", "text": "<提示词>" }
  ]
}
```

⚠️ **图片在前，提示词在后**。
⚠️ **`asset_pointer` 用 `sediment://`** —— 上游抓包实证是这个前缀；
`file-service://` 只在解析侧被认过（**发送侧未实证**）⇒ 用实证过的那个。
⚠️ **还要带 `metadata.attachments[]`**（`id` / `name` / `size` / `width` / `height` / `mime_type` / `source:"local"`）
⇒ 上游 `prepare` 从这里收 `attachment_mime_types`（排序去重）与 `prepare_image_upload_ids`。
⚠️ **`prepare_image_upload_ids` 最多 2 个** ⇒ ≥3 直接 **422** ⇒ 我们对外也限 2 张。

**每一条失败路径上，上游都不会留下「我们找不到的文件」**（这是记账提前的目的）：

| 失败点 | 上游有没有这个文件 | 我们的账本 | 用户看到的 | 谁来清 |
|---|---|---|---|---|
| **步 1 失败**（拿不到 `file_id`） | **没有** | 无记录 | 502 | 不用清 |
| **步 2 失败**（字节没传完） | **有**（空的/半截的） | 有，`state='reserved'` | 502 | 清理 worker（同步后删） |
| **步 3 失败**（字节传完，没标记完成） | 有 | 有，`state='reserved'` | 502 | 同上 |
| **生图失败**（上传成功） | 有（完整） | 有，`state='ready'` | 502 | 同上 |
| **成功** | 有 | 有，`state='ready'` | 图片 | 保留期到了删 |

⚠️ **步 2 失败 ⇒ 用同一个 `upload_url` 重传**（Put Blob 覆盖同一个 blob ⇒ 幂等）⇒ 传完再走步 3。
⚠️ **步 2/3 都失败 ⇒ 那个文件可能压根不在 library 清单里**（上游没登记）⇒ 清单删不到它
⇒ 记为风险 **U10**（**规格 §13**）。缓解：重传；再失败就**记账 + 告警**，等上游自己回收。

### 4.13.5 上游文件账本与清理（**两段式**）

```sql
CREATE TABLE IF NOT EXISTS upstream_files (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    -- ═══ ① 账号维度：这个文件在谁的云存储里 ═══
    account_id         INTEGER NOT NULL,
    -- ═══ ② 会话维度：我们自己的批次 id（一次生成 ⇒ n 行共享它）═══
    session_id         TEXT    NOT NULL DEFAULT '',
    -- ═══ ③ 缓存维度：**该删的时刻** ═══
    --    url 模式  = created_at + retention
    --    upload 参考图 = created_at（立即待删）
    --    b64 不缓存   = created_at（立即待删）
    expires_at         TIMESTAMP,

    -- ═══ 归属 ═══
    -- ⚠️ **不建独立的会话表 ⇒ 归属校验只能落在每一行上**（见本节末）。
    api_key_id         INTEGER NOT NULL DEFAULT 0,

    -- ═══ 文件身份 ═══
    -- ⚠️ **存裸 file_id**（不带 sediment:// 前缀）—— 这样能直接和上游
    --    /backend-api/files/library/nodes 返回的 file_id 对上（对账 / 删 / 查）。
    --    要用指针时自己拼 "sediment://" + file_id。
    file_id            TEXT    NOT NULL,
    -- ⚠️ **区分「我们上传的」与「ChatGPT 生成的」**：
    --    'upload'   = 我们上传的参考图（中间产物，删得最早）
    --    'download' = ChatGPT 生成的图（交付物，保留期 1h / 24h）
    image_type         TEXT    NOT NULL,
    conversation_id    TEXT    NOT NULL DEFAULT '',   -- 上游会话 id（下载端点要它）
    -- ⚠️ **下面三个字段只有同步之后才有**（删除要用它们，§4.13.7）
    library_file_id      TEXT  NOT NULL DEFAULT '',   -- libfile_xxx
    parent_directory_id  TEXT  NOT NULL DEFAULT '',   -- libdir_xxx
    file_name            TEXT  NOT NULL DEFAULT '',   -- 文件名（删除时原样带回去）
    mime_type            TEXT  NOT NULL DEFAULT '',
    -- ⚠️ **大小以 `file_size_bytes` 为准**（§4.13.7 ③）：
    --    同步之后这列被上游的值覆盖；同步之前先填我们自己送的字节数。
    file_size_bytes    INTEGER NOT NULL DEFAULT 0,
    -- ⚠️ **两态**：reserved = 已拿到 file_id 但字节还没传完（崩在步 2/3 ⇒ 仍有 file_id 可删）
    --            ready   = 字节传完（步 3 成功 / 生图成功）
    state               TEXT    NOT NULL DEFAULT 'reserved',

    created_at          TIMESTAMP NOT NULL,
    synced_at           TIMESTAMP,            -- 最后一次从上游列表对上的时间
    deleted_at          TIMESTAMP             -- NULL = 还没删
);

-- ① 账号维度：查某账号的资源（封号 ⇒ 清空它）、压力统计
CREATE UNIQUE INDEX IF NOT EXISTS idx_uf_acct_file ON upstream_files(account_id, file_id);
CREATE INDEX IF NOT EXISTS idx_uf_account ON upstream_files(account_id, deleted_at);
-- ② 会话维度：查某次生成返回了哪些图
CREATE INDEX IF NOT EXISTS idx_uf_session ON upstream_files(session_id, image_type, deleted_at);
-- ③ 缓存维度：查该删的（expires_at <= now 且还没删）
CREATE INDEX IF NOT EXISTS idx_uf_live    ON upstream_files(deleted_at, expires_at);
-- 归属：会话找回时校验
CREATE INDEX IF NOT EXISTS idx_uf_key    ON upstream_files(api_key_id);
```

⚠️ **三列撑起三个维度** —— **账号** ⇒ `account_id` · **会话** ⇒ `session_id` ·
**缓存时间** ⇒ `expires_at` ⇒ 「查这个账号的资源」「查某次会话的图片集」「查该删的」
**都是一条 SQL**，不需要第二张表。

⚠️ **`api_key_id` 是「不建会话表」的代价** ——
`GET /v1/sessions/{id}` 必须校验「这个会话属于当前 API Key」；
没有独立的会话表 ⇒ **归属信息只能落在每一行上**（n 行重复同一个整数，代价可忽略）。
⇒ **不要省这一列** —— 省了就是越权：任何持有有效 key 的人，拿别人的 `session_id` 就能取图。

⚠️ **`expires_at` 取代「created_at + 配置里的 retention」** ——
保留期可能被改，而**行上的到期时刻是固定的** ⇒ 改配置只影响**之后**新建的行。

⚠️ **「封号 ⇒ 清空这个账号的资源」怎么落**：
`SELECT ... WHERE account_id = ? AND deleted_at IS NULL` ⇒ 列出 ⇒ 同步清单拿三字段 ⇒ 批量删。
⇒ **自动化**：账号进 `banned` 状态 ⇒ 清理 worker 自动把它删干净（§4.13.5「封号清理」）。

⚠️ **`conversation_id` 是下载要用的**：
`GET /backend-api/files/download/{file_id}?download_intent=false&inline=true&conversation_id={id}`。

**两种 `image_type` 的保留期不同**（保留期 = `expires_at - created_at`）：

| image_type | 是什么 | 保留期 | 理由 |
|---|---|---|---|
| `upload` | **我们上传的参考图** | **0**（同步到就删） | 参考图是**中间产物**，不是交付物；每账号只多 m 张，但它是我们**放进去**的，最该早点清 |
| `download` | ChatGPT 生成的图 | **`url` 模式 ⇒ `files.retention`（1h / 24h 可配）**；**`b64_json` 模式 ⇒ 0**（生成完就删） | 交付物 —— `url` 模式的签名 URL 有效期 1h，必须保证 URL 有效期内文件还在 |

⚠️ **存储压力兜底**：某账号云存储占用逼近 **500MB**（阈值 400MB）⇒ **不等保留期**，立刻清最老的。
⇒ 否则会出现「号看着还活着、但生不了图」—— 最难查的那类故障。
⚠️ **占用数字直接取上游的 `file_size_bytes`**（§4.13.7 的清单接口给）⇒ **不用我们自己估算**。
⚠️ **账本里 `file_size_bytes` 列的口径**：同步之后 = 上游的 `file_size_bytes`（**唯一真相**）；同步之前 = 我们自己送的字节数（上传时声明的 `file_size`）⇒ **同步时被覆盖**。详见 §4.13.7 ③。

#### 两段式：先同步，后删除

⚠️ **删除需要 `library_file_id` + `parent_directory_id` + `file_name`**（上游 delete-batch 的 body 要这三个）
⇒ 我们生图/上传时**只拿到 `file_id`** ⇒ **必须先查上游清单**才能删。

```
① 同步（每个账号，按需 / 定期）
   GET /backend-api/files/library/nodes?... （翻页，见 §4.13.7）
   ⇒ 逐条 upsert 进 upstream_files：补齐 library_file_id / parent_directory_id /
     file_name / mime_type / bytes
   ⇒ **算出该账号的云存储占用**（Σ file_size_bytes）⇒ 压力兜底直接用
   ⇒ 账本里有、列表里没有的 file_id ⇒ **上游已经没了** ⇒ 记 deleted_at

② 删除（到期时）
   从账本取 library_file_id / parent_directory_id / file_name
   ⇒ POST /backend-api/files/library/files/delete-batch（**可批量**）
   ⇒ 成功 ⇒ 记 deleted_at；失败 ⇒ worker 重试
```

⚠️ **「同步」与「删除」解耦** —— 同步是**只读 + 补字段**，删除是**写**。
⇒ 同步失败**不影响删除**（只是拿不到 library_file_id ⇒ 这条先跳过，下轮再说）。
⚠️ **上传/生成时如果响应里就带 `library_file_id`** ⇒ 直接写进账本 ⇒ **可以立刻删**（不必等同步）。
⇒ 两条路都留着：**有就用，没有就等同步补**。

⚠️#### 封号清理（账号维度）

⚠️ **账号被封 ⇒ 它的云存储要清空** —— 不然这些资源**永远占着那个号的 500MB**，
而号已经废了，资源留着毫无意义。

```
账号进 banned 状态
  ⇒ 清理 worker 扫出该账号所有未删的行：
     SELECT … WHERE account_id = ? AND deleted_at IS NULL
  ⇒ 同步该账号清单（拿三字段）⇒ 批量 delete-batch ⇒ 逐条记 deleted_at
  ⇒ ★ **这是「账号维度」这条索引的用处**（idx_uf_account）
```

⚠️ **手动触发也要能**：admin 端点「抹除账号」时，同步清它的上游资源（§8.4）。

⚠️ **因此「`uploaded` 子请求结束即删」在事实上做不到** ——
删除要 `library_file_id`，而它**只有同步才有** ⇒ 真实语义是
「**同步到它之后立刻删**」，不是「子请求结束立刻删」。
⇒ **删除路径统一成**：「**同步（定期 or 按需）→ 拿三字段 → 批量删**」。
⇒ **按需同步**：要删的时候**当场触发一次该账号的同步**（只读、成本低）
⇒ 子请求结束 ⇒ 触发同步 ⇒ 拿到三字段 ⇒ 立刻删 ⇒ 参考图不占着账号的 500MB。
⇒ **同步带 1 分钟缓存**（同一账号 1 分钟内不重复翻页）⇒ 批量请求不会把清单接口打爆。

### 4.13.6 `image_url`（远程参考图）的 SSRF 防护

⚠️ **让我们的网关去拉调用方给的任意 URL = 教科书级 SSRF**：
可以打内网 `10.x` / `172.16.x` / `192.168.x`、环回 `127.x`、
链路本地（**云元数据接口 `169.254.169.254`**）、IPv6 的 `::1` / `fc00::/7` / `fe80::/10`。

⇒ **`image_url` 支持，但必须带齐防护**（这是它与 multipart 唯一的差别）：

| 防护 | 做什么 |
|---|---|
| 协议 | **只允许 `http` / `https`**（禁 `file:` / `gopher:` / `data:` / `ftp:`） |
| **走我们的代理** | 用该账号的代理拉（"做代理"）⇒ **DNS 由代理端解析** ⇒ 本地预检只是 best-effort（见下） |
| IP 预检 | 拉之前**本地解析一次** ⇒ 命中私有 / 环回 / 链路本地 / 组播 / 保留段 ⇒ **拒绝** |
| **禁跟随重定向** | `CheckRedirect` 直接返回错误 ⇒ 重定向到内网的路径被掐断；**不逐跳重验**（干脆不跟） |
| 大小 | 读 body 时**限流**（≤ 10 MiB，超了立刻断）⇒ 防止打爆内存 |
| 超时 | 整条请求有 ctx 超时（默认 30s） |
| 次数 | 一次请求里**最多 2 个**远程图（与参考图数量上限一致） |

⚠️ **残余风险（写进文档，不装作没有）**：
因为**走代理**，DNS 在**代理端**解析 ⇒ 本地的 IP 预检**可以被 DNS rebinding 绕过**
（第一次解析是公网 IP，代理那次解析是内网 IP）。
⇒ 这是「走代理」的固有代价。
⇒ **缓解**：① 代理是我们自己的（不是开放的公共代理）⇒ 它的出网策略由我们控制；
② 若要更严，可对**已知内网段**在代理侧也拒（代理是 v6 段或 resin 的受控出口，风险低）。

⚠️ **拉下来的字节也要走同样四道闸**（10 MiB / mime 以文件头实测为准 / 4096 px / 数量 ≤2）⇒
**远程图和上传图在闸门上是同一套**。

### 4.13.7 上游云存储清单与删除（**实证**）

**这两个接口是 2026-12-04 实测确认的** ⇒ **U1（删除端点）解决**。

#### ① 列账号云存储

```
GET https://chatgpt.com/backend-api/files/library/nodes
      ?entry_surface=library
      &include_hidden_files=false
      &include_files=true
      &include_saved_entities=true
      &defer_sharing_badges=true
      &include_sites=false
      &include_folder_counts=false
      &include_onedrive=false
      &hydrate_folder_thumbnails=true
```

**请求头**（和生图域一致，走同一套身份）：`authorization: Bearer <access_token>` ·
`chatgpt-account-id: <account_id>` · `oai-device-id` / `oai-did` · `oai-language` ·
`origin: https://chatgpt.com` · `referer: https://chatgpt.com/` · `User-Agent: <模板 UA>`。

**响应**：

```json
{
  "items": [
    {
      "kind": "file",
      "id": "libfile_0b65cb7d1020819183cc0eb25cdee079",
      "file_id": "file_00000000d01881fbbb006f66d34ba114",
      "name": "Symmetrical Soft Light Portrait.png",
      "parent_directory_id": "libdir_49baa2609d3c81918b83a64f0ba4932e",
      "is_root_level": true,
      "mime_type": "image/png",
      "file_extension": "png",
      "file_size_bytes": 1863025,
      "library_file_category": "image",
      "state": "ready",
      "thumbnail_url": "https://chatgpt.com/library/files/libfile_0b65cb7d1020819183cc0eb25cdee079/thumbnail",
      "created_by": "user-xxx",
      "origination_message_id": "3702ec0a-…",
      "origination_thread_id": "6b126d5f-…",
      "app_id": "chatgpt-web",
      "expires_at": null,
      "trashed_at": null
    }
  ],
  "cursor": "library-nodes:v1:eyJvcmRlcl9ieV90aW1lIjoi…"
}
```

⚠️ **`cursor` 是分页游标** ⇒ **要翻页才能列全**（`cursor` 编码里能看到排序键是时间）。
⇒ **翻页上限必须设**（默认 10 页 / 约 200 条）—— 文件多了会翻很多页。
⚠️ **`expires_at` / `trashed_at`** 给了资产的生命周期线索（**当前都是 null**）。

#### ② 批量删除

```
POST https://chatgpt.com/backend-api/files/library/files/delete-batch
Content-Type: application/json

{
  "files": [
    {
      "library_file_id": "libfile_0b65cb7d1020819183cc0eb25cdee079",
      "file_id": "file_00000000d01881fbbb006f66d34ba114",
      "parent_directory_id": "libdir_49baa2609d3c81918b83a64f0ba4932e",
      "file_name": "Symmetrical Soft Light Portrait.png"
    }
  ]
}
```

**响应**：

```json
{
  "success": true,
  "files": [
    { "library_file_id": "libfile_0b65cb7d1020819183cc0eb25cdee079", "success": true, "status_code": 200 }
  ]
}
```

⚠️ **可一次删多个** ⇒ 清理 worker 应该**批量删**（一次删 N 条），别一条一条打。
⚠️ **逐条返回 `success` / `status_code`** ⇒ **批量里可能部分失败** ⇒ 必须**逐条判**，
失败的那几条**留在账本里**（`deleted_at` 留空）⇒ 下一轮再试。

#### ③ 大小口径：`file_size_bytes` 是**唯一**的真相

⚠️ **上游云存储占用了多少，就以清单里的 `file_size_bytes` 为准** ——
它是上游**实际**记的字节数（单位是**字节**，不是 KB / MB）。

| 场景 | 大小从哪来 |
|---|---|
| **存储压力兜底**（逼近上限就提前清） | **该账号清单里所有未删项的 `file_size_bytes` 之和** |
| **同步之后**账本里的 `bytes` | **覆盖成 `file_size_bytes`** |
| **同步之前**（刚上传/刚生成，还没同步） | 先填**我们自己的**字节数（上传时声明的 `file_size`）⇒ 同步后被上游的值覆盖 |

⚠️ **两路的值不一致时，以 `file_size_bytes` 为准** —— 它才是上游**实际占**的量；
我们本地记的只是「我们送上去多少」。
⚠️ **单位是字节，不要再换算**（别把 KB/MB 当字节再乘 1024）⇒ 直接用整数。
⚠️ **压力阈值的单位统一是字节**：配置写 `400MiB` ⇒ 代码里 `419430400`；
上游标称的 500MB 上限按 `500 * 1024 * 1024 = 524288000` 字节对照（⚠️ 上游口径未实证，
⇒ **阈值取 400MiB 留足余量**，别贴着上限卡）。

#### Go 侧接口（放 `internal/imgapi`，因为是上游协议）

```go
// internal/imgapi/library.go（**我们新增**）

// LibraryFile 是上游云存储里的一个文件。
type LibraryFile struct {
    FileID            string  // file_xxx        ← 与我们的账本对应
    LibraryFileID     string  // libfile_xxx     ← 删除要用
    ParentDirectoryID string  // libdir_xxx      ← 删除要用
    Name              string  // 文件名           ← 删除要用
    MimeType          string
    SizeBytes         int64
    State             string  // "ready" / …
    ThumbnailURL      string
    CreatedAt         time.Time
}

// ListLibraryFiles 列账号云存储里的文件（**自动翻页**）。
// 入参：ctx；opts —— MaxPages（翻页上限，0 ⇒ 默认 10）。
// 出参：([]LibraryFile, string, error) —— 文件列表、下一游标（空 ⇒ 到底了）、错误。
//
// ⚠️ **翻页上限是硬的** —— 账号文件多了会列不全 ⇒ 调用方要能识别「没列全」。
func (c *Client) ListLibraryFiles(ctx context.Context, opts ListOptions) ([]LibraryFile, string, error)

// DeleteLibraryFiles 批量删除。
// 入参：ctx；files —— 待删（必须带 library_file_id / parent_directory_id / file_name）。
// 出参：([]DeleteResult, error) —— **逐条结果**（批量里可能部分失败）。
func (c *Client) DeleteLibraryFiles(ctx context.Context, files []LibraryFile) ([]DeleteResult, error)
```

⚠️ **两个接口都要用该账号自己的身份**（同一代理 + 同一指纹 + 同一 uTLS 画像）⇒
用 `identity.Identity.ImageClient()` 造出来（§4.11.2）。

### 4.13.8 使用示例

```go
// 受理：落盘 + 校验（multipart 与 image_url 走同一条路）
imgs, err := saver.SaveAll(ctx, reqID, files)
if err != nil { return err }        // 400 / 413
defer saver.Cleanup(ctx, dir)        // 整个请求生命周期结束就删（成功/失败/客户端断开都删）

// 子请求里：用这个账号的身份上传
// ⚠️ **Upload 内部第一步就是记账**（步 1 拿到 file_id 立刻写账本，state='reserved'），
//    三步走完再改成 state='ready' ⇒ 崩在步 2 也知道 file_id ⇒ 能删。
up, err := uploader.Upload(ctx, lease.Account.ID, lease.Client, imgs[0])
if err != nil {
    // 该子请求失败；但账本里**已经有 file_id** ⇒ 清理 worker 会把它删掉
    // ⇒ 上游云存储不会因为我们的失败而积累垃圾。
}

// 生图成功后：记一行 image_type='download'（交付物）
// ⚠️ **file_id 存裸的**（不带 sediment://）—— 才能和上游清单接口对上
ledger.RecordUpstreamFile(ctx, refimage.UpstreamFile{
    AccountID: lease.Account.ID, FileID: gen.FileID,   // 生成图的 file_id
    ConversationID: up.ConversationID, Kind: "generated",
    State: refimage.StateReady, FileSizeBytes: gen.Bytes,
    SessionID: req.SessionID, APIKeyID: req.TokenID,
    ExpiresAt: time.Now().Add(retention), CreatedAt: time.Now(),
})

// —— 云存储同步（每账号，定期 + 删除前按需）——
// ⚠️ **用该账号的身份**（同代理 + 同指纹）⇒ identity.ImageClient()
// ⚠️ **同步有 1 分钟缓存** ⇒ 批量请求不会把清单接口打爆
files, cursor, err := client.ListLibraryFiles(ctx, imgapi.ListOptions{MaxPages: 10})
if err != nil { /* 同步失败不影响删除，只是这轮拿不到 library_file_id */ }

// 逐条 upsert：补齐 library_file_id / parent_directory_id / file_name / bytes
for _, f := range files {
    if f.TrashedAt != nil { continue }        // 已进回收站 ⇒ 跳过
    store.UpsertUpstreamFile(ctx, refimage.UpstreamFile{
        AccountID: accID, FileID: f.FileID,
        LibraryFileID: f.LibraryFileID, ParentDirectoryID: f.ParentDirectoryID,
        FileName: f.Name, MimeType: f.MimeType, FileSizeBytes: f.SizeBytes,
        State: refimage.StateReady, SyncedAt: ptr(time.Now()),
    })
}
// ⇒ **该账号的云存储占用 = Σ f.SizeBytes**（压力兜底直接用）

// —— 删除（到期时，批量）——
// ⚠️ **必须先同步**（拿到 library_file_id / parent_directory_id / file_name 三件套）
if needSync { syncNow(ctx, accID) }
res, err := client.DeleteLibraryFiles(ctx, toDelete)   // toDelete 带 library_file_id 等三个字段
if err != nil { /* 整批失败 ⇒ 重试 */ }
for _, r := range res {
    if r.Success {
        store.MarkUpstreamFileDeleted(ctx, r.AccountID, r.FileID, time.Now())
    }
    // ⚠️ **批量里可能部分失败** ⇒ 失败的那些 deleted_at 留空 ⇒ 下一轮再试
}
```

---

## §4.14 我们自己的下载 URL `internal/imgurl`

> **定位**：给 `response_format=url` 一个**调用方真的能打开**的 URL。
> **零依赖**（只用 `crypto/hmac` + `encoding/base64` + `encoding/json`）。

### 4.14.1 为什么必须自己签（**这是 O6② 改判的根因**）

⚠️ **上游资产 URL 需要鉴权** —— 上游抓包实证：

> `GET /backend-api/files/download/{file_id}?download_intent=false&inline=true&conversation_id={id}`
> 返回 JSON 含 `download_url`，指向 `https://chatgpt.com/backend-api/estuary/content?...`，
> **且需要 Bearer Token 才能访问**。

⇒ **上游没有任何免鉴权的图片 URL** ⇒ 「把上游 URL 直接返给调用方」= 返一个调用方打不开的链接。

⇒ **我们的方案（B 案）**：返**我们自己签的 URL**，
调用方来取时我们**用账号的身份**去上游下载再回字节 ⇒ **不落盘**（保住 O6② 的原意：省掉一次下载）。

| 方案 | 形态 | 落盘 | 结论 |
|---|---|---|---|
| A | `https://host/images/{path}` | 要 | v1 没有对象存储 / WebDAV，要新建一整套（存储 + 索引 + 清理 + 缩略图）⇒ 超出 v1 范围 |
| **B** | `https://host/v1/files/{token}` | **不落盘** | ✅ **定稿**（2026-12-04） |

### 4.14.2 模型与 API

```go
package imgurl

// Payload 是 URL 里携带的信息。
type Payload struct {
    AccountID      int64     `json:"a"`
    FileID         string    `json:"f"`
    ConversationID string    `json:"c"`
    ExpiresAt      time.Time `json:"e"`
}

// Signer 签发与校验下载 URL。
type Signer struct { /* ... */ }

// NewSigner 造一个签名器。
// 入参：
//   secret —— HMAC 密钥（**只从配置/环境变量来，不进代码、不进日志、不进错误文本**）；
//   ttl    —— URL 有效期（默认 1h）；
//   baseURL —— 对外根地址（拼 URL 用）。
// 出参：*Signer。
func NewSigner(secret []byte, ttl time.Duration, baseURL string) *Signer

// Sign 签一个下载 URL。
// 入参：p —— 载荷（ExpiresAt 为零值 ⇒ now+ttl）。
// 出参：(string, error) —— 完整 URL，形如 `{baseURL}/v1/files/{token}`。
func (s *Signer) Sign(p Payload) (string, error)

// Verify 校验并解出载荷。
// 入参：token —— URL 里的那截。
// 出参：(Payload, error)
//   - 签名不匹配 ⇒ 错误（**不回显 token**）
//   - 已过期 ⇒ 错误（对外 410 Gone）
func (s *Signer) Verify(token string) (Payload, error)
```

**token 的形态**：`base64url(payload_json)` + `"."` + `base64url(HMAC-SHA256(secret, payload_json))`
⇒ **无状态**（不落库、不查表）⇒ 校验是纯计算（O(1) 成本、零 IO）。

### 4.14.3 下载端点的流程（在 gateway，L2）

```
GET /v1/files/{token}
  ① imgurl.Signer.Verify(token)      → 过期 ⇒ 410；签名不对 ⇒ 404（不区分，避免探测）
  ② accountpool 查这个账号 → 取**当前有效**的 access_token
       ⚠️ 必须是**当前**的 —— 签发之后账号可能已经刷新过 token
  ③ identity 造客户端（同一代理 + 同一指纹 + 同一 uTLS 画像）
  ④ imgapi 下载上游文件：
       GET /backend-api/files/download/{file_id}?download_intent=false&inline=true
           &conversation_id={conversation_id}   ⇒ {"download_url": "..."}
       GET download_url  （带 Bearer）⇒ 字节
  ⑤ 原样回字节（Content-Type 用记账里记的 mime）
```

⚠️ **第 ④ 步是「两跳」** —— 第一跳拿 `download_url`，第二跳才拿字节。
⇒ **签名 URL 里的 `conversation_id` 不能省**（第一跳要它）。
⚠️ **上游文件可能已被删**（保留期过了 / 被清理 worker 删了）⇒ 对外 **404**。
⚠️ **账号可能已被封** ⇒ 上游返 401 ⇒ 对外 **502**（不是 401 —— 调用方的 token 是好的）。

### 4.14.4 时效与保留期的关系（**必须对齐**）

```
签名 URL 有效期        1h    （files.url_ttl）
上游文件保留期        24h   （files.retention）   ← 必须 ≥ URL 有效期
⚠️ 会话的到期时间 = 各行的 expires_at（同一批次一样）⇒ **不单独配置**
```

⇒ **URL 有效期内，上游文件一定还在** ⇒ 调用方什么时候来取都能拿到。
⇒ 若调小保留期，**必须同步调小 URL 有效期**，否则调用方会拿到 404。
⇒ **保留期 1h / 24h 可配**（用户明确要求两个档）⇒ 配置校验强制 `retention ≥ url_ttl`。

⚠️ **URL 过期 ⇒ 410 Gone**（不是 404）—— 让调用方知道「过期了，重新生成」。
⚠️ **会话过期 ⇒ 410 Gone**（端点 `/v1/sessions/{id}`）—— 同理。
⚠️ **会话剩余寿命 < `url_ttl`** ⇒ 重新签的 URL 用**剩余寿命**当 ttl ⇒ 不会签出「必然 404」的链接。

---

## §5 代理池 `internal/proxy`

> **定位**：**来源 → 分配 → 取用** 三层。
> **依赖**：无业务依赖（只用 `util` 的日志/脱敏）。
> 对应规格 §4（代理库）。gptrgtry 已有 `FileProvider` / `APIProvider` / `Pool` / `PoolAllocator` / `EmailAllocator` / `Redact` —— **搬**；本节新增三个件。

### 5.1 两层结构

```
来源层（只读，回答「有哪些代理」）
  ├─ FileProvider   静态：文件里的一批            ← 搬
  ├─ APIProvider    静态：远端拉一批              ← 搬
  └─ FuncProvider   动态：func(ctx, identity) → 绑定   ← ★新增
       ├─ resin 式：用户名 {platform}.{account}，口令 = 网关 token
       └─ v6 式：  用户名 s-{sha256(email)前12}，服务端哈希映射到段内 IPv6

分配层（管理，回答「谁用哪条」）
  └─ Allocator: Allocate(email) / Release(email) / List()
       ├─ EmailAllocator  粘性型（动态源）：email → 身份 → URL，同号永远同出口   ← 搬
       └─ FileAllocator   静态型的管理版：顺序发牌                                  ← ★新增
       ⚠️ **多源有序降级**：来源是一个**有序列表**，前一个源不可用就退到下一个   ← ★新增
```

⚠️ **只有两层 —— 取用层整个取消**（O4 定）：
gptrgtry 的取用层 `Pool` = **探活 + 出口 IP 去重 + 跨进程已用状态**，
这三样**我们全不要**：

| 原本的 | 为什么不要 |
|---|---|
| 探活 | ⚠️ **「坏代理」的代价已被「逐行失败隔离」兜住**（D11）—— 登录失败只丢那一行。多一次探活 = 多一次网络往返 + 每个号入场慢几十秒 |
| 出口 IP 去重 | **出口可以共用**（D12）⇒ 「一号一未用出口」这个约束不存在 |
| 跨进程已用状态 | 同上 ⇒ 没有「已用」要记 |

⚠️ **代价（说清楚）**：文件里若有坏代理，它**永远留在候选池**（没有状态记它坏）⇒ 会被反复发给新账号
⇒ **导入失败率 ≈ 代理池的脏率**。但文件是运营手里的**只读输入** ⇒ 运营自己清文件。

### 5.2 新增件的导出 API

```go
package proxy

// ── 来源层 ──

// Binding 是一条代理绑定。
type Binding struct {
    // URL 代理地址。
    // ⚠️ **可能带口令** ⇒ 不许直接进日志 / 错误文本 / 控制台。
    //    要显示就用 Redact(URL)。
    URL string
    // Identity 身份标识（不含口令）。退出后端用它把请求落到同一条出口。
    Identity string
}

// Provider 是一个代理来源。
type Provider interface {
    // Name 来源名（诊断 / 日志用）。
    Name() string
    // Allocate 为一个身份分配一条代理。
    // 入参：ctx；identity —— 身份标识（通常是 email 派生）。
    // 出参：(Binding, error) —— ⚠️ **error 里不许出现带口令的 URL**。
    Allocate(ctx context.Context, identity string) (Binding, error)
}

// FuncProvider 是一个动态来源：把一个函数包装成 Provider。
type FuncProvider struct { /* ... */ }

// NewFuncProvider 构造动态来源。
// 入参：name —— 来源名；fn —— 分配函数。
// 出参：*FuncProvider。
func NewFuncProvider(name string, fn func(ctx context.Context, identity string) (Binding, error)) *FuncProvider

// Name 来源名。
func (p *FuncProvider) Name() string

// Allocate 调 fn 分配。
// 入参：ctx；identity。
// 出参：(Binding, error)。
func (p *FuncProvider) Allocate(ctx context.Context, identity string) (Binding, error)

// OrderedSource 是**多源有序降级**。
type OrderedSource struct { /* ... */ }

// NewOrderedSource 构造有序来源。
// 入参：providers —— 按优先级排列的来源列表（**第一个是主源**）。
// 出参：*OrderedSource。
func NewOrderedSource(providers ...Provider) *OrderedSource

// Name 汇总名（把各源名拼起来）。
func (s *OrderedSource) Name() string

// Allocate 依次尝试各来源。
// 入参：ctx；identity。
// 出参：(Binding, error) —— 全部来源都失败时返回聚合错误（**只带源名与失败原因，不带凭据**）。
//
// ⚠️ **不重试**：identity 由 email 派生 ⇒ 同号永远落同一个身份 ⇒ 同一条出口。
//    降级到下一个源意味着**换了出口** —— 这是「主源不可用」时的兜底，可接受。
func (s *OrderedSource) Allocate(ctx context.Context, identity string) (Binding, error)

// ── 分配层 ──

// Allocator 是分配层的管理接口。
type Allocator interface {
    // Allocate 为一个账号分配代理绑定。
    // 入参：ctx；email。
    // 出参：(url, identity, err) —— ⚠️ **err 里不许出现带口令的 URL**。
    Allocate(ctx context.Context, email string) (url string, identity string, err error)
    // Release 释放一个账号的绑定。
    // 入参：ctx；email。
    // 出参：error。
    Release(ctx context.Context, email string) error
    // List 列出当前的所有绑定。
    // 入参：ctx。
    // 出参：([]Binding, error)。
    List(ctx context.Context) ([]Binding, error)
}

// ⚠️ **这个接口自动满足 `accountpool.ProxyAllocator`** ——
//    后者只要求 `Allocate(ctx, email) (url, identity string, err error)`，
//    Go 的接口是结构化的 ⇒ **导入器可以直接吃 proxy.Allocator**。

// FileAllocatorOptions 是静态分配器的可调项。
type FileAllocatorOptions struct {
    // Logger 日志器。
    Logger *slog.Logger
}

// FileAllocator 是静态代理池的分配器（**管理版**）。
type FileAllocator struct { /* ... */ }

// NewFileAllocator 构造静态分配器。
// 入参：src —— 来源（一般是 FileProvider）；opts —— 可调项。
// 出参：*FileAllocator。
func NewFileAllocator(src Provider, opts FileAllocatorOptions) *FileAllocator

// Allocate 顺序发牌一条代理。
// 入参：ctx；email。
// 出参：(url, identity, err) —— 候选池空 ⇒ 返回错误。
//
// ⚠️ **发牌是顺序的**（同一池子里的两条代理不发给同一个号）。
// ⚠️ **发牌不写文件** —— 绑定落在账号行上（规格 §4.3）。
// ⚠️ **不做「已跑过号」排除** —— 出口可以共用（D12）。
func (a *FileAllocator) Allocate(ctx context.Context, email string) (url string, identity string, err error)

// Release 释放一个账号的绑定（把它放回候选池尾部）。
func (a *FileAllocator) Release(ctx context.Context, email string) error

// List 列出当前绑定。
func (a *FileAllocator) List(ctx context.Context) ([]Binding, error)
```

### 5.3 代理纪律（写进代码注释，不是一句口号）

| # | 纪律 | 实现落点 |
|---|---|---|
| 1 | **必须走代理** —— 直连 `auth.openai.com` / `chatgpt.com` 必 403 | 每次装配客户端时断言 `client.GetProxy() == 期望值`，不符 ⇒ **装配失败**（不静默直连） |
| 2 | **代理 URL 不许进日志** | 统一走 `proxy.Redact(url)`（搬 gptrgtry） |
| 3 | **IPv6 出口也是出口** | 风控不区分 v4/v6，一样会被批量停用 |
| 4 | **出口 IP 在拿到 token 那一刻就记账** | 不能等整条流程跑完 |
| 5 | **一号一身份 ⇒ 同号永远同出口** | 账号行的 `proxy_url` / `proxy_identity` 是**绑定事实源**（identity 由 email 派生 ⇒ 天然一对一）。⚠️ **不要求「一个出口只服务一个号」** —— 出口可以共用 |
| 6 | **代理文件是只读候选池** | 不建库存表、不写回文件（规格 §4.3） |
| 7 | **不探活** | 坏代理的失败由「逐行失败隔离」兜住（D11）；探活只是提前发现，代价是每次分配多一次网络往返 |

⚠️ **第 1 条的断言**：gptrgtry 的 `httpclient` / `imgapi` 建 client 时如果代理 URL 解析失败会**静默直连**。
⇒ 我们在 `accountpool` 的 client 工厂里加一道断言。

### 5.4 使用示例

```go
// 来源：v6 优先，resin 备用，file 兜底
src := proxy.NewOrderedSource(
    proxy.NewFuncProvider("ipv6", func(ctx context.Context, id string) (proxy.Binding, error) {
        return proxy.Binding{
            URL:      fmt.Sprintf("http://s-%s:%s@127.0.0.1:33300", id, os.Getenv("V6_TOKEN")),
            Identity: id,
        }, nil
    }),
    proxy.NewFuncProvider("resin", func(ctx context.Context, id string) (proxy.Binding, error) {
        return proxy.Binding{
            URL:      fmt.Sprintf("http://US.%s:%s@127.0.0.1:33300", id, os.Getenv("RESIN_TOKEN")),
            Identity: id,
        }, nil
    }),
    proxy.NewFileProvider("./data/proxies.txt"),
)

// 分配层：顺序发牌（⚠️ 不做「已跑过号」排除 —— 出口可以共用）
alloc := proxy.NewFileAllocator(src, proxy.FileAllocatorOptions{})

// 导入器直接吃它（接口自动满足）
imp := accountpool.NewImporter(store, alloc, accountpool.ImportOptions{...})
```

---

## §6 搬 / 改 / 新写 清单

### 6.1 全量清单

| 包 | 动作 | 说明 |
|---|---|---|
| `internal/util` | **搬** | 工具（UUID、日志、脱敏） |
| `internal/browserfp` | **搬** | 指纹模板库（12 个模板）。⚠️ TLS profile 硬编码 `Chrome_146` ⇒ 见 §6.3 |
| `internal/httpclient` | **搬** | uTLS client（bogdanfinn/tls-client v1.15.1） |
| `internal/auth` | **搬** | 登录 / 刷新（密码 + TOTP MFA） |
| `internal/register` | **搬 + 改** | 注册。⚠️ 需加 `Language` / `Timezone` / 指纹模板字段（见 §6.3） |
| `internal/totp` | **搬** | TOTP 计算 |
| `internal/imgapi` | **搬** | 生图协议逆向（sentinel → finalize → conversation → 下载） |
| `internal/imgquota` | **搬** | 额度探针 |
| `internal/usage` | **搬 + 改** | 用量统计。⚠️ **记录粒度改成「子请求 + request_id」**（O8）⇒ 三个口径：调用数 / 成功图数 / 失败数 |
| `internal/limiter` | **搬** | 令牌桶 / 访问令牌 |
| `internal/cliconf` | **搬** | CLI 配置（`-key=value` + `${ENV}` 展开） |
| `internal/authrefresh` | **搬 + 改** | ⚠️ `RefreshOutcome` **要加过期时刻字段**（见 §6.3） |
| `internal/proxy` | **搬 + 加** | 搬 `FileProvider`/`APIProvider`/`Pool`/`PoolAllocator`/`EmailAllocator`/`Redact`；**加** `FuncProvider`/`OrderedSource`/`FileAllocator` |
| `internal/pool` | **不搬** | ⚠️ 整套不搬。状态机由 `accountpool` 重新实现（§4.3） |
| `internal/identity` | **新写** | §4.11 —— 身份档案 + 三个客户端工厂 |
| `internal/queue` | **新写** | §2 |
| `internal/worker` | **新写** | §3 |
| `internal/accountpool` | **新写** | §4（含 §4.11 的 `internal/identity`） |
| `internal/imagesize` | **新写** | §4.13.1 —— **只读图片文件头**（PNG / JPEG / WEBP），零依赖 |
| `internal/refimage` | **新写** | §4.13 —— 参考图：校验 → 落盘 → 上游三步 → 记账 → 清理 |
| `internal/imgjob` | **新写** | §4.12 —— 生图编排：校验 → 拆 n → **先取 n 个号** → 并行 → 聚合 |
| `internal/imgurl` | **新写** | §4.14 —— **我们自己签的**下载 URL（HMAC，零依赖） |
| `internal/imgapi`（新文件） | **搬 + 改** | ⚠️ **新增 `upload.go`** —— 上游三步上传（`POST /files` → `PUT upload_url` → `POST /files/{id}/uploaded`）+ 会话删除 + **带 `conversation_id` 的下载**（§4.13.4） |
| `internal/usage`（新表） | **新写** | `usage_records` —— 子请求粒度（O8） |
| `internal/accountpool`（新表） | **新写** | `upstream_files` —— 上游资产账本（O6③，含 `conversation_id`） |
| `internal/gateway` | **搬 + 改** | 路由、鉴权、白名单、限流、多图拆分、错误映射**全留**；只改依赖指向 `accountpool` |
| `internal/app` | **新写** | 装配层（起 store / pool / gateway / 控制台） |
| `internal/web` | **新写** | 控制台 |
| `cmd/gateway` | **搬 + 改** | 改壳 |
| `cmd/gptimg2` | **新写** | 我们的 CLI：`import` / `serve` / `control` |

### 6.2 搬 gateway 时**必须逐个核**的点

| # | 位置 | 问题 | 怎么改 |
|---|---|---|---|
| 1 | `gateway.AccountPool` 接口 | 类型名从 `pool.*` 变成 `accountpool.*` | 删掉 gateway 里那个接口定义，改用 `accountpool.Pooler` |
| 2 | `lease.Account` | 类型从 `pool.Account` 变成 `accountpool.Snapshot` | 逐个核字段名（§4.2 / §4.5.2） |
| 3 | `pool.Trigger*` / `pool.Params` / `pool.Transition` | 全部换成 `accountpool.*` | 纯改名，语义一致 |
| 4 | `pool.Status*` | 值域一致 | 纯改名 |
| 5 | `writeError(w, status, errType, message)` | ⚠️ **参数顺序是 `(status, errType, message)`** | 别写反 |
| 6 | `imgapi.New(...)` 每请求新建 client | ⚠️ 等于每请求换指纹 | 改成用 `Lease.Client` |
| 7 | `generateOnce` 释放时用 `context.WithoutCancel(ctx)` | 保留 —— 归还必须发生 | 不改 |
| 8 | `Release` 返回的 `Transition` | 原来被**丢弃**（返回值不用） | 我们让返回值有意义（§4.5.2），但 gateway 忽略它也没关系 |
| 9 | `outwardTable` 错误映射 | 保留 | 不改 |
| 10 | `classifyUpstream` | ⚠️ **先查额度、后判策略** | 保留（这条是对的） |
| 11 | `n > 1` 是**串行**的 | 规格要「多图拆分」 | ⚠️ 待确认是否改并行（§8） |
| 12 | `clientAddr` 只信 `RemoteAddr` | 保留 | 不改 |

### 6.3 搬的过程中**必须改**的三处

| # | 位置 | 现状 | 必须改成 |
|---|---|---|---|
| 1 | `internal/pool` 的 sqlite DDL | **没有 token 过期列** | 加 `access_token_expires_at` / `refresh_token_earliest_refresh_at` / `refresh_token_expires_at`（§4.4.2） |
| 2 | `authrefresh.RefreshOutcome` | `{AccessToken, RefreshToken, Dead, Reason}` | 加 `AccessTokenExpiresAt` / `RefreshEarliestRefreshAt` / `RefreshExpiresAt`（§6.10 三个时刻） |
| 3 | `register.Config` | 没有语言 / 时区 / 指纹模板字段 ⇒ **auth client 永远是 zh-CN + Asia/Shanghai** | 加 `Language` / `Timezone` / `UserAgent` / `FingerprintID`，并让 `register.newClient` 透传 |
| 4 | `browserfp.Template` | 没有 TLS 画像字段 | 加 `TLSProfile`（§4.11.3）；**v1 全部模板的 UA 版本统一到 146**，模板改名 |
| 5 | 各处「造客户端」的地方 | **各造各的** ⇒ 同一个号在不同环节是不同浏览器 | 全部收敛到 `internal/identity` 的三个工厂（§4.11.2） |

⚠️ **第 3、4、5 条是一件事**：身份档案的统一入口。
⚠️ **第 3 条特别重要**：注册与登录**用的是同一套固定 locale**，
指纹模板库里的 `Timezone` 字段**根本没被用上** ⇒ 模板之间只剩 UA 的差别。
⇒ 不改这条，「12 个模板」是假的。
⚠️ **第 5 条是根本**：只要每个环节各自造客户端，「一号一指纹」就只能靠记得传对参数来维持 ——
而人是会忘的。**收敛到一个入口 ⇒ 不一致在结构上不可能。**

### 6.4 一处**必须重新考虑**的：TLS profile

⚠️ gptrgtry 的 TLS profile **硬编码 `profiles.Chrome_146`**，
而 tls-client v1.15.1 只自带 `chrome_144` / `chrome_146`。
浏览器指纹模板库里却有 chrome146/147/148 三档。
⇒ **模板说自己是 147/148，TLS 握手却是 146 的** ⇒ 指纹自相矛盾。

| 方案 | 做法 | 代价 |
|---|---|---|
| **A（推荐）** | 模板库只留 **chrome_146 一档**（win/mac/linux × 1 = 3 个模板），TLS profile 与之对齐 | 模板数变少；但**指纹是自洽的** |
| B | 升 tls-client 到有 147/148 的版本 | 依赖升级，可能带进别的行为变化 |
| C | 模板分两档：TLS 用 146，UA 用 146/147/148 | ⚠️ **UA 与 TLS 不一致** ⇒ 比 A 更糟 |

⚠️ 我倾向 **A**：**宁可模板少，不要指纹自相矛盾**。

---

## §7 端到端时序（三个典型场景）

### 7.1 一次正常生图

```
客户端 ──POST /v1/images/generations──▶ gateway
  鉴权 / 白名单 / 限流
  ├─ pool.Acquire(ctx, nil)
  │    Pop() → 快照 → 二次校验 token → inflight 标记 → Lease{快照, client}
  ├─ imgapi.Client.Generate(ctx, req)      ← 用 Lease.Client（per-account）
  │    （参考图上传 → sentinel → finalize → conversation SSE → 资产指针 → 两跳下载）
  ├─ pool.Release(ctx, lease, TriggerSuccess, Params{})
  │    快照回队列 + 投递 StateTask{Trigger:Success} 到状态通道（不等）
  └─ 记 usage
返回 200 + 图片
```

⚠️ **请求线程一次 DB 写都没有** —— 全在 worker 那边异步做。

⚠️ **`n > 1` 或带参考图时，流程不一样** —— 先 `AcquireN(n)` **一次取 n 个号**，
取不到就 **503**（**零上游调用**）⇒ 再 n 个 goroutine 并行；
每个子请求**各自上传**参考图（`file_id` 是账号态 ⇒ **n×m 次上传**）。
完整流程见 §4.12.5。

### 7.2 一次 401

```
网关 401
  └─ pool.Release(lease, TriggerUnauthorized)
       快照丢弃 + 从 live 移除
       投递 RefreshTask{ID, Force:true, Requeue:true}
       ⇒ 立刻返回 502 给客户端（**不等续期**）
续期 worker（单消费者）
  ① 重读 DB
  ② Force ⇒ 跳过二次判定
  ③ 落 need_refresh
  ④ refresh（30s）
  ⑤ 成功 ⇒ **先落库**（SaveTokens：新 access + 新 refresh + 三个过期时刻）
  ⑥ 再回热池（造快照 + client + 推队列 + 写 fresh→in_use）
  ⑦ 失败且 invalid_grant ⇒ 落 dead + 摘除 + 释放 client
     失败但网络错 ⇒ 保持 need_refresh ⇒ worker 重试 ⇒ 耗尽后由巡检②重新投递
```

### 7.3 一次 429

```
网关 429
  └─ pool.Release(lease, TriggerRateLimited, Params{RetryAfter})
       快照丢弃 + 投递 StateTask{Trigger:RateLimited}
状态 worker
  ① 重读 DB（状态必须是 in_use，否则幂等跳过）
  ② **查额度**（15s，不消耗生图次数）
  ③ 额度=0 ⇒ quota_exhausted（until = 额度重置时刻）
     额度>0 ⇒ fresh（号没问题，偶发限流）
     查不到 ⇒ cooldown（保守）
  ④ 落库 + 记 used_count
补货器
  额度>0 的号回到 fresh ⇒ 下一轮被捞（但 used_count 高 ⇒ 排后面 ⇒ 不会立刻被领）
```

### 7.4 一次 403

```
网关 403
  └─ pool.Release(lease, TriggerForbidden)
       快照丢弃 + 投递 StateTask{Trigger:Forbidden}
状态 worker
  ① 落 suspect（until = now+30m），forbidden_count +1
  ② 达到阈值(3) ⇒ 落 banned
  ③ 释放 client
  ④ banned 后不再回池，等人工
```

### 7.5 一次生图产生的上游资产

```
生图成功 ⇒ 上游给了资产（file_id + conversation_id）
  ⇒ 记进 upstream_files（account_id / file_id / conversation_id / image_type='download' / file_size_bytes）
  ⇒ 返给调用方：
     - response_format=b64_json ⇒ 下载上游文件 → 流式 base64 → 响应（**不落盘**）
     - response_format=url      ⇒ **签一个我们自己的 URL**（/v1/files/{token}，1h 有效）
                                  ⇒ 调用方来取时，我们用账号身份两跳下载 → 回字节（**不落盘**）
     ⚠️ **不是上游的 URL** —— 上游资产 URL 需要 Bearer 鉴权，返出去调用方也打不开（§4.14.1）
  ⇒ 删上游会话（DELETE /backend-api/conversation/id/{id}）
上游文件清理 worker（每 1 分钟）
  ⇒ 到保留期（默认 2h）⇒ 调上游删除 ⇒ 记 deleted_at
  ⇒ ⚠️ **存储压力兜底**：某账号未删字节逼近 500MB ⇒ 立刻清最老的
```

⚠️ **参考图（image_type='upload'）不走这个流程** —— 它**同步到之后立刻删**（§4.13.5）。
⚠️ **「立刻删」的实现 = 触发一次按需同步 → 拿三字段 → 批量删**（删除要 `library_file_id`，只有同步有）。

⚠️ **删除端点已实证**（2026-12-04）⇒ 清理 worker **可以真删**：
`POST /backend-api/files/library/files/delete-batch`（批量，可一次删多个）。
⚠️ **但删除要清单接口才有的三个字段**（`library_file_id` / `parent_directory_id` / `file_name`）
⇒ **两段式**：**先同步清单**（`GET /backend-api/files/library/nodes`，cursor 分页）⇒ 再批量删（§4.13.7）。
⚠️ **批量里可能部分失败** ⇒ 逐条判 `success`；失败的 `deleted_at` 留空 ⇒ 下一轮再试（**不能整批当成功**）。
⚠️ **同步失败不等于泄漏** —— 账本照样记，压力统计照样算，下一轮再试。

---

## §8 决定清单（**已全部定稿**）

> D1–D5 是结构性决定，D6–D12 是细节决定，D13 是讨论中新增的。
> **全部已由你拍板**，本文档已按定稿改完。

### 8.1 结构性决定

| # | 问题 | **定稿** |
|---|---|---|
| **D1** | `internal/pool` 整体搬不搬 | **不搬** —— DB 租约模型与热池根本冲突；状态机我们重写一遍（语义逐字一致） |
| **D2** | 队列库要不要去重 | **不去重** —— handler 的二次判定已经保证幂等，再加去重是第二套机制 |
| **D3** | 续期通道并发数 | **固定 1** —— refresh token 轮换 ⇒ 并发续期 = 误杀好号 |
| **D4** | 「退场通道」改名 | **改名「状态通道」** —— 它也承载「成功写回 fresh」，叫退场不准确 |
| **D5** | 巡检「每轮最多 5 条」 | **每类 5 条（合计 15）** —— 共享预算会让「清孤儿」挤掉「找待续期」 |

### 8.2 细节决定

| # | 问题 | **定稿** |
|---|---|---|
| **D6** | 快照里带不带 refresh_token | **不带** —— 只在续期 worker 里从 DB 现读；**顺带规避「拿着已轮换的旧 token 去续期 ⇒ 好号被判 dead」** |
| **D7** | 429 查不到额度 | **重试 1~2 次确认**；**401 ⇒ 落 need_refresh 走续期**（不是额度问题）；还查不到 ⇒ **cooldown**（§4.6.2 三条支路） |
| **D8** | 续期后怎么更新队列里的快照 | **队列加 `UpdateIf` 原地改**（位置不变）；inflight 的号用 `RecordPendingToken` |
| **D9** | `Lease` 里放什么 | **`Lease{Snapshot, Client}`** —— 请求线程拿不到 refresh_token；client 由池子建一次（顺带修好「每请求换指纹」） |
| **D10** | 模板库的 TLS 画像 | **12 个模板全保留，UA 版本统一到 146，模板改名，模板加 `TLSProfile` 字段** —— 差异维度（平台/时区/语言/分辨率）一个不少；将来地基能出新版本时**只加模板不改代码** |
| **D11** | 导入的落库怎么提交 | **两阶段**：并发登录（事务外）→ 剔除重复邮箱 → **单事务批量写** |
| **D12** | 「已跑过号」的出口怎么记 | **不记** —— **出口可以共用**（我们的出口是按 email 派生的专用身份，不是公用池 IP）⇒ `Exclusion` 整套取消 |
| **D13** | 身份档案放哪 | **新增 `internal/identity` 库** —— 身份档案 + 三个客户端工厂（登录 / 刷 token / 生图 共用同一套）⇒ **「一号一 IP 一 指纹一 profile」在结构上没法不一致**（§4.11） |

### 8.3 其它十五项（**已全部定稿**）

| # | 主题 | **定稿** |
|---|---|---|
| **O1** | **控制台形态** | 单页 HTML（`embed`，原生 JS + `fetch` 轮询，**无 npm 构建**）+ `/admin/*` JSON API + `ADMIN_TOKEN` 鉴权，与 `/v1/*` **同端口**。端点表见 §8.4。**加账号的「出口身份」是只读回显**（identity 由 email 派生，手填会破坏「同号永远同出口」）；**不做代理池明细页**（与「不建库存表」一致） |
| **O2** | **多图 × 参考图** | **并行**执行；**等全部完成、全成功才 200**，有失败则返回第一个失败的错误码，**已成功的张数如实记 usage**。**参考图 v1 做**（≤2 张，§4.13）。⚠️ **`n` 的上限按形态区分**：b64_json ≤ **4**、url ≤ **10**（§4.12.4） |
| **O3** | **账号注册整条链路** | **`register` + `mailbox` 这轮搬进来但不接线**（v1 不提供任何触发入口）；**清单 JSONL 扩展成能携带身份**（`device_id` / `fingerprint_id` / `access_token` / `refresh_token`）⇒ 注册产物复用与「已登录好的号直接进池」都有了 |
| **O4** | **代理库 file 型「做好管理」** | **不做出口去重、不做跨进程状态、不做探活** ⇒ **取用层整个取消，代理库从三层变两层**（§5.1）；候选池启动时**按 URL + 出口 IP 合并去重**；文件是只读输入，坏代理由运营自己清 |
| **O5** | **补号从哪来** | ① **批量**（清单 → `gptimg2 import`，**先实现**）② **单个**（控制台表单，**预留**，端点契约先定、实现往后）。两条路共用同一套登录流程。v1 不做自动补号 |
| **O6** | **生图返回形态** | 用 OpenAI 标准的 **`response_format`**（不传 / `b64_json` / `url`）。⚠️ **`url` 模式 2026-12-04 改判**：上游资产 URL **需要 Bearer 鉴权**（上游抓包实证）⇒ 「直接返上游 URL」**不可行** ⇒ 改成**返我们自己签的 URL**（`/v1/files/{token}`，**不落盘**，1h 有效，§4.14）；上游文件**保留一段时间再删**（`generated` 2h / `uploaded` **同步到之后立刻删**）+ **存储压力兜底**（逼近 500MB ⇒ 立刻清最老的）；新表 **`upstream_files`** 记 `file_id`（**裸 id**）+ `conversation_id` + **两态 `state`**（`reserved`/`ready`）|
| **O7** | **apikey 管理** | `gsk_<32位随机>`，**只存 SHA-256 哈希**；带 `name` / `created_at` / `disabled` / 每 key 速率；**只做速率限流，不做总额度**；软删吊销；明文只显示一次 |
| **O8** | **用量口径** | **子请求粒度 + `request_id`**；三个口径：**调用数**（`COUNT(DISTINCT request_id)`）· **成功图数**（`SUM(images)`，账单口径）· **失败数**（健康度口径）；账号维度也记；**保留额度巡检**（120 分钟）+ 控制台显示「额度采集时间」 |
| **O9** | **参考图上传链路** | **v1 做**：新增 `POST /v1/images/edits`（multipart，OpenAI 标准）；`generations` **也收 multipart**（按 Content-Type 分派，共用解析器）。参考图 **1–2 张**（上游 `prepare_image_upload_ids` 硬上限，≥3 ⇒ 422）。**远程 `image_url` 也收**（2026-12-04 改判：走**我们的代理**拉取 + SSRF 防护，§4.13.6），拉回来后与上传件走**同一条四道闸 + 落盘 + 上传**的路。落临时文件 → 上游三步 → ⚠️ **每个子请求各传一遍**（`file_id` 是账号态 ⇒ **n×m 次上传**） |
| **O10** | **参考图的四道闸** | 单张 ≤ **10 MiB**（超了 **413**）· mime ∈ {png, jpeg, webp}（**以文件头实测为准**，不信调用方说的 Content-Type）· 宽高各 ≤ **4096 px**（超了 400）· 数量 ≤ 2（超了 400）。⚠️ 这四道闸 chatgpt2api **一个都没有**（它 `io.ReadAll` 全进内存、无 mime 校验、无像素校验）⇒ **这是我们比它强的地方，不是抄它** |
| **O11** | **参数怎么处理**（2026-12-04 改判） | **实现**：`size`（→ `aspect_ratio` 映射，§4.12.3.1）· `quality`（→ prompt 软实现，§4.12.3.2）· `image_url`（→ 代理拉取，§4.12.3.3）。**400**：上游一个都没有、假装支持比报错更糟 ⇒ `mask` / `stream` / `input_fidelity` / `background` / `output_format` / `output_compression` / `partial_images` |
| **O12** | **「先取 n 个号」** | n 个子请求**先全部取到号**再开始任何上游调用（`accountpool.Pool.AcquireN`，全有或全无）⇒ 取不到就 **503**，**一个上游调用都没发生** ⇒ 不会出现「生成了 3 张、整体报错、3 个号的额度白烧、调用方一张拿不到」。受理时 `n > 有剩余额度的账号数` ⇒ **503 + Retry-After** |
| **O13** | **上游会话也删**（⚠️ **2026-12-04 改判**） | ⚠️ **缓存期内不删** —— 缓存期内会话还在，才能「凭会话 ID 找回这组图片」（§4.12.7）。⇒ **到期才删**（保留期到了 ⇒ 删会话 + 删文件）；**b64 模式不缓存 ⇒ 生成结束就删会话**（不留痕迹）。⚠️ **删会话是否连带删附件未实测**（U11）⇒ **逐文件删仍要做**（文件可能不在会话里）。⚠️ chatgpt2api **只在文本路径删**，图片路径不删 ⇒ 它的账号会话在堆积 |
| **O14** | **上游云存储两段式管理** | 上游云存储（每账号 **500MB**）**清单与删除**用两个实证接口：`GET /backend-api/files/library/nodes`（cursor 分页）拿 `library_file_id` / `parent_directory_id` / `file_name` / `file_size_bytes`；`POST /backend-api/files/library/files/delete-batch` 批量删（**逐条结果，可能部分失败**）。⚠️ **删除必须要清单里才有的三个字段** ⇒ 设计成**两段式**：**同步**（把清单 upsert 进 `upstream_files`）→ **删除**（到期时带齐三字段批量删，失败项下一轮再试）。⇒ **删除路径统一成「同步 → 拿三字段 → 批量删」**，要删时**当场按需同步一次**（同步带 1 分钟缓存）⇒ 参考图才能「同步到就删」。⚠️ **记账提前到「拿到 `file_id` 的那一刻」**（`state='reserved'`）⇒ 崩在上传中途也知道 `file_id` ⇒ 能删 ⇒ **上传失败不会在账号云存储里留垃圾**。本地 `upstream_files.file_id` **存裸 id**（不带 `sediment://`）⇒ 正好对上清单的 `file_id`；引用时才拼 `sediment://`。存储压力**直接用上游的 `file_size_bytes`**（§4.13.7 ③） |
| **O15** | **`image_url` 走代理拉取** | 远程图**不是**让上游去拉，而是**我们**用**账号身份的那个代理**去拉（SSRF 防护 §4.13.6：协议白名单 / 私网地址拒绝 / **禁跟随重定向** / 大小上限 / 超时）⇒ 拉回落盘 → 走**和上传件完全相同**的四道闸 → 上游三步 ⇒ 拿到 `file_id`。⚠️ **代理侧解析 DNS** ⇒ 留一个 DNS rebinding 残余风险（记为 §13 风险） |
| **O16** | **缓存开关 + 会话 ID 找回** | **缓存**：上游的生成图要不要留。⚠️ **url 模式必须缓存**（不缓存 ⇒ 我们签的 URL 立刻失效 ⇒ 契约破了）⇒ 所以开关落点是 **`cache_mode: "url"(默认) | "all"`**：`"url"` ⇒ 只有 url 模式缓存、b64 模式生成完就删（**仍要记账才能删** ⇒ `session_id` 留空 + `expires_at = created_at`）；`"all"` ⇒ 两种都缓存。**不提供 `"none"`**。<br>**会话 ID 找回**：响应头 `X-Gptimg2-Session-Id`（+ CORS expose）给出**我们自己的批次 ID**（⚠️ **不是上游的 `conversation_id`** —— n 个子请求分给 n 个账号 ⇒ n 个上游会话 ⇒ 上游任何一个都拿不回「这组」）⇒ 端点 `GET /v1/sessions/{session_id}`（**API Key 必带 + 校验归属**）⇒ 重新签 URL（不重新下载上游）。**保留期 1h / 24h 可配**。<br>⚠️ **不建独立的会话表** —— 会话 = `upstream_files` 里 `session_id` 相同的那组行；**一张表覆盖三个维度**：账号 `account_id` · 会话 `session_id` · 缓存时间 `expires_at`（+ 归属 `api_key_id`，§4.13.5） |

### 8.4 控制台端点表（O1）

| 方法 | 路径 | 用途 | 备注 |
|---|---|---|---|
| GET | `/` | 控制台单页 | `embed` 进二进制；列表 5s / 健康 3s 轮询 |
| GET | `/admin/accounts` | 账号列表 | 分页 + 按状态筛选 + 排序 |
| GET | `/admin/accounts/{id}` | 账号详情 | 含最后错误、额度、出口、指纹 |
| POST | `/admin/accounts/{id}/disable` | 禁用 | `in_use` ⇒ **409** |
| POST | `/admin/accounts/{id}/enable` | **解禁** | ⚠️ **异步**（先 refresh 探针 + 可换出口） |
| POST | `/admin/accounts/{id}/erase` | 抹除 | 删行 + 抹 token；`in_use` ⇒ **409** |
| POST | `/admin/accounts` | 加账号 | ⚠️ **异步**，返回任务 id（O5②，预留） |
| GET | `/admin/tasks/{id}` | 任务状态 | 加账号 / 解禁的进度 |
| GET | `/admin/pool` | 池子状态 | 水位（当前/目标）、各状态计数、worker 统计、丢弃计数 |
| GET | `/admin/capacity` | 总生图容量 | ⚠️ **必须带「额度采集时间」** |
| GET | `/admin/usage` | 用量 | 当天 / 7 天 / 30 天 |
| GET | `/admin/keys` | API Key 列表 | 只显示前缀 + 哈希前 8 位 |
| POST | `/admin/keys` | 创建 API Key | ⚠️ **明文只显示一次** |
| DELETE | `/admin/keys/{id}` | 吊销 | 软删 |
| GET | `/admin/keys/{id}/usage` | 该 key 的用量 | |

---

## §9 附录：这份文档与规格的关系

| 文档 | 管什么 |
|---|---|
| `2026-12-03-gptimg2-v1-design.md` | **整体规格**：目标、范围、契约、时序、配置 |
| **本文档** | **我们加的九个库的落地形态**：包名、函数签名、图谱、使用示例、逻辑细节 |
| `2026-12-04-gptimg2-v1-implementation.md` | ⚠️ **已作废**（在设计定稿前抢跑了）—— 定稿后重写 |

⚠️ **本文档与规格冲突时，以规格为准**（规格是已审过的），
并把冲突记下来回填到规格里 —— 目前已知的十一处：

| # | 冲突 | 怎么改 |
|---|---|---|
| ① | 规格 §6.6 的 `RemoveByID` 在泛型队列里没法实现（`T` 没有 `ID` 字段） | 改成 `RemoveIf(pred)` + `accountpool.Pool.RemoveAccount(id)` 包装 |
| ② | 规格 §6.5.6 写「channel 有界 + 背压」，§6.6 写「队列用 mutex+Cond」 | **统一成队列库** —— worker 通道也是 `queue.Queue[T]`，容量 1024 |
| ③ | 规格 §6.9 写「退场时把出口记入『已跑过号』集合」 | **已删** —— D12 定稿：**出口可以共用**，没有「已跑过号」的集合、没有排除表 |
| ④ | 规格 §6.1 把 worker 通道叫「退场通道」 | **改名「状态通道」** —— D4 定稿：它也承载「成功写回 fresh」 |
| ⑤ | 规格 §7.2 / §9 写「`url` 模式直接返上游的资产 URL」 | **改判** —— 上游资产 URL **需要 Bearer 鉴权** ⇒ 改成返**我们自己签的 URL**（§4.14，O6） |
| ⑥ | 规格 §2.2 把「改图 / 图生图（参考图上传）」列进「v1 不包含」 | **移进 v1** —— 参考图链路已设计完（§4.13，O9–O11） |
| ⑦ | 规格 §7.3 / §2.2 把 `size` / `quality` 当「接受并忽略」，把远程 `image_url` 当「不支持」 | **改判** —— `size` → `aspect_ratio`、`quality` → prompt 软实现、`image_url` → 代理拉取，三者**都实现**（§4.12.3，O11、O15）；只有上游没有的参数才 400 |
| ⑧ | 规格 §8.1 写「上传件子请求结束即删 / 生成件 2h 后删」 | **改成两段式** —— 删除需要清单接口才有的 `library_file_id` / `parent_directory_id` / `file_name` ⇒ **先同步清单、再批量删**（§4.13.7，O14） |
| ⑨ | 规格 §9.7 写「图片子请求结束后就删上游会话」，与「缓存 24h + 凭会话 ID 找回」**直接矛盾** | **改判** —— **缓存期内不删会话**，到期才删；b64 模式（不缓存）生成结束就删（O13、O16、§4.12.7）。⚠️ **删会话是否连带删附件未实测**（U11）⇒ 逐文件删仍要做 |
| ⑩ | 规格 §11 写 `storage.upstream_retention: "2h"`、`files.url_ttl: "1h"` | **改成三档** —— `files.retention`（上游保留，**1h / 24h 可配**）· `files.url_ttl`（签名 URL）· `files.cache_mode` ⇒ 强制 `retention ≥ url_ttl`。⚠️ **会话的到期时间不再单独配** —— 它 = 各行的 `expires_at`（同一批次一样）⇒ 少一个配置项、少一处可能配歪的地方 |
| ⑪ | 规格 §9.8 写「另建 `generation_sessions` 表」 | **删掉那张表** —— 一张 `upstream_files` 就能覆盖**账号 / 会话 / 缓存时间**三个维度（`account_id` / `session_id` / `expires_at`）⇒ 少一张表、少一处同步问题。⚠️ **代价：归属校验只能落在每行的 `api_key_id` 上**（n 行重复同一个整数） |

⚠️ **另一处方向性的补充**（不是冲突，是规格没写的）：
规格 §3 定了「一号一 IP 一 指纹」，但**没有定「身份档案从哪来、谁造客户端」**
⇒ 本文档新增 `internal/identity`（§4.11）：**所有环节的客户端统一从账号行推身份档案来造**。

⚠️ **第三处方向性的补充**（规格没写、但必须写）：
规格 §6/§7 没说「n 个子请求怎么分配账号」⇒ 本文档定 **`AcquireN` 全有或全无**（§4.12.5，O12）
—— 否则「生成了 3 张、整体报错、额度白烧」是必然发生的。
