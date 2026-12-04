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
| **L1 我们加的** | `identity` 身份档案 · `queue` 通用队列 · `worker` worker 闭环框架 · `accountpool` 账号池 · `proxy` 代理池 | **新写** | 本文档 §2–§5 逐个函数定死 |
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

### 0.3 我们加的五个库，一句话各是什么

| 库 | 一句话 | 依赖谁 |
|---|---|---|
| `internal/identity` | **一号一 IP 一 指纹一 profile** 的代码化：身份档案 + 三个客户端工厂 | `browserfp` `httpclient` `auth` `imgapi`（L0） |
| `internal/queue` | 一个**不认业务**的 FIFO 队列库 | 无 |
| `internal/worker` | 一个**不认业务**的「投递 → 消费 → 巡检 → 看门狗」闭环框架 | 无 |
| `internal/accountpool` | 账号池：模型 + 状态机 + 存储 + 内存热池 + 三类 worker 的业务处理 | `queue` `worker` `identity` |
| `internal/proxy` | 代理池：来源 → 分配 → 取用，三层 | 无业务依赖（只用标准库 + `util` 的脱敏） |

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
      │         │  用它的 FIFO 队列                                      │
      │         ▼                                                    │
      │   ┌────────────┐                                               │
      │   │   queue    │                                               │
      │   └────────────┘                                               │
      │                                                               │
      │   ┌────────────┐                                               │
      │   │  identity  │  （一号一 IP 一 指纹一 profile）                │
      │   └─────┬──────┘                                               │
      │         │ 造客户端                                               │
      │   ┌─────┴──────┐        ┌────────────┐                        │
      │   │   proxy    │        │            │                        │
      │   └────────────┘        │  accountpool│ ◀── 边界在 accountpool │
      │                          └────────────┘                        │
      └───────────────────────────────────────────────────────────────┘
              │                    │                    │
              ▼                    ▼                    ▼
      ┌───────────────────────────────────────────────────────────────┐
      │  L0 基础设施（搬）                                             │
      │  imgapi · auth · register · browserfp · httpclient · util     │
      │  token · usage · limiter                                       │
      └───────────────────────────────────────────────────────────────┘
```

**四条依赖铁律：**

1. **`queue` 不依赖任何东西**（连 `util` 都不依赖）⇒ 换掉它只需要重写这一个包。
2. **`worker` 不依赖任何业务包** ⇒ 它是**机制**，账号池是**业务**。worker 不知道「账号」是什么。
3. **`identity` 不依赖 `accountpool`** ⇒ 身份档案只认「账号行里的哪几个字段」（`identity.Row`），
   账号行怎么存是 `accountpool` 的事。**反依赖会成环。**
4. **`accountpool` 不依赖 `gateway`** ⇒ 依赖方向永远是 `L2 → L1 → L0`，没有反向边、没有环。

⚠️ **`accountpool` 与 `gateway` 的接口边界**：`gateway` 需要「取号 / 归还」两个能力。我们**在 `accountpool` 里定义这个接口**（`accountpool.Pooler`），`gateway` 依赖它 —— 而不是反过来。这样 `gateway` 换成别的池子实现也不影响 `accountpool`。

### 1.2 运行时的库应用关系（一次生图请求穿过哪些库）

```
客户端
  │  POST /v1/images/generations
  ▼
┌───────────────────────���──────────────────────────────────────┐
│ gateway.Server                                           (L2)│
│  ① 鉴权      → token.Service          (L0)                │
│  ② 白名单    → gateway.Whitelist                          │
│  ③ 限流      → limiter.Limiter         (L0)                │
│  ④ 解析请求  → gateway.ParseImageRequest                  │
│  ⑤ 拆 n 个子请求                                             │
│     每个子请求：                                             │
│       ⑥ 取号   → accountpool.Pool.Acquire      (L1)  ──┐   │
│       ⑦ 建客户端 → identity.ImageClient       (L1)   │   │
│       ⑧ 生图   → imgapi.Client.Generate       (L0)   │   │
│          └─ httpclient/bogdanfinn (带代理+uTLS)(L0)   │   │
│       ⑨ 归还   → accountpool.Pool.Release      (L1)  ──┘   │
│  ⑩ 记用量    → usage.Store                  (L0)            │
└────────────────────────────────────────────────────────────┘
                    │
                    │ ⑥⑨ 触发的状态变更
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
## §4 账号池 `internal/accountpool` · 身份档案 `internal/identity`

> **定位**：账号的**模型 + 状态机 + 存储 + 内存热池 + 三类后台处理**。
> **依赖**：`queue`（队列）· `worker`（框架）· L0 的 `imgapi` / `auth` / `browserfp` / `util`。
> **不依赖** `gateway`（依赖方向永远是 L2 → L1 → L0）。
> 对应规格 §5（入场）、§6（账号池）、§6.10（token 有效期）、§6.11（在用状态可见）。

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
    // Bytes 资产大小（用于存储压力兜底）。
    Bytes int64
}

// UpstreamFileHandler 清理上游云存储里的资产。
type UpstreamFileHandler struct { /* ... */ }

func NewUpstreamFileHandler(opts UpstreamFileOptions) *UpstreamFileHandler

// Handle 删一个上游资产。
// 入参：ctx；t。
// 出参：error —— 删失败 ⇒ 走 worker 重试；连续失败 ⇒ 记账 + 告警。
//
// ⚠️ **删除端点未探明**（规格 §13 U1）—— 候选 `DELETE /backend-api/files/{file_id}`。
// ⚠️ **删除要用账号自己的身份**（identity.AuthClient）⇒ 同一出口、同一浏览器。
func (h *UpstreamFileHandler) Handle(ctx context.Context, t UpstreamFileTask) error
```

**上游文件账本**（新表，规格 §9 + O6③）：

```sql
CREATE TABLE IF NOT EXISTS upstream_files (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id  INTEGER NOT NULL,
    file_id     TEXT    NOT NULL,
    kind        TEXT    NOT NULL,      -- 'uploaded' | 'generated'
    bytes       INTEGER NOT NULL DEFAULT 0,
    created_at  TIMESTAMP NOT NULL,
    deleted_at  TIMESTAMP             -- NULL = 还没删
);
CREATE INDEX IF NOT EXISTS idx_uf_account ON upstream_files(account_id, deleted_at);
```

**清理逻辑**（每 1 分钟一轮）：

```
① 按保留期捞：created_at < now - retention 且 deleted_at IS NULL
② ⚠️ **存储压力兜底**：若某账号「未删字节数」逼近 500MB（阈值可配，默认 400MB）
   ⇒ **不等保留期**，立刻清该账号最老的文件
   ⇒ 否则会出现「号看着还活着、但生不了图」—— 最难查的那类故障
③ 调上游删除 ⇒ 成功记 deleted_at；失败 ⇒ worker 重试
```

⚠️ **保留期必须 ≥ 上游资产 URL 的有效期**（规格 §13 U2 待实测）⇒ 先定 2 小时。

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
    // Release 归还一个账号。
    Release(ctx context.Context, lease Lease, trigger Trigger, params Params) (Transition, error)
}
```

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
| `internal/usage`（新表） | **新写** | `usage_records` —— 子请求粒度（O8） |
| `internal/usage`（新表） | **新写** | `upstream_files` —— 上游资产账本（O6③） |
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
生图成功 ⇒ 上游给了资产（file_id）
  ⇒ 记进 upstream_files（account_id / file_id / kind='generated' / bytes）
  ⇒ 返给调用方：
     - response_format=url    ⇒ 直接返上游的资产 URL（**不下载、不落盘**）
     - response_format=b64_json ⇒ 下载上游文件 → base64 → 响应（**不落盘**）
上游文件清理 worker（每 1 分钟）
  ⇒ 到保留期（默认 2h）⇒ 调上游删除 ⇒ 记 deleted_at
  ⇒ ⚠️ **存储压力兜底**：某账号未删字节逼近 500MB ⇒ 立刻清最老的
```

⚠️ **⚠️ 这个环节有两处未实测**（规格 §13 U1/U2）：删除端点、上游 URL 的有效期。
⇒ **v1 验收必须实测**：不然后面这两块是猜的。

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

### 8.3 其它八项（**已全部定稿**）

| # | 主题 | **定稿** |
|---|---|---|
| **O1** | **控制台形态** | 单页 HTML（`embed`，原生 JS + `fetch` 轮询，**无 npm 构建**）+ `/admin/*` JSON API + `ADMIN_TOKEN` 鉴权，与 `/v1/*` **同端口**。端点表见 §8.4。**加账号的「出口身份」是只读回显**（identity 由 email 派生，手填会破坏「同号永远同出口」）；**不做代理池明细页**（与「不建库存表」一致） |
| **O2** | **多图 × 参考图** | **并行**执行（`n > 10` ⇒ 400）；**等全部完成、全成功才 200**，有失败则返回第一个失败的错误码，**已成功的张数如实记 usage**。参考图 **v1 不做**（规格 §2.2） |
| **O3** | **账号注册整条链路** | **`register` + `mailbox` 这轮搬进来但不接线**（v1 不提供任何触发入口）；**清单 JSONL 扩展成能携带身份**（`device_id` / `fingerprint_id` / `access_token` / `refresh_token`）⇒ 注册产物复用与「已登录好的号直接进池」都有了 |
| **O4** | **代理库 file 型「做好管理」** | **不做出口去重、不做跨进程状态、不做探活** ⇒ **取用层整个取消，代理库从三层变两层**（§5.1）；候选池启动时**按 URL + 出口 IP 合并去重**；文件是只读输入，坏代理由运营自己清 |
| **O5** | **补号从哪来** | ① **批量**（清单 → `gptimg2 import`，**先实现**）② **单个**（控制台表单，**预留**，端点契约先定、实现往后）。两条路共用同一套登录流程。v1 不做自动补号 |
| **O6** | **生图返回形态** | 用 OpenAI 标准的 **`response_format`**（不传 / `b64_json` / `url`）；`url` 模式**直接返上游的资产 URL、不落盘** ⇒ 规格 §11 的 `images_dir` 去掉；上游文件**保留一段时间再删**（默认 2h）+ **存储压力兜底**（逼近 500MB ⇒ 立刻清最老的）；新表 **`upstream_files`** 记 `file_id` |
| **O7** | **apikey 管理** | `gsk_<32位随机>`，**只存 SHA-256 哈希**；带 `name` / `created_at` / `disabled` / 每 key 速率；**只做速率限流，不做总额度**；软删吊销；明文只显示一次 |
| **O8** | **用量口径** | **子请求粒度 + `request_id`**；三个口径：**调用数**（`COUNT(DISTINCT request_id)`）· **成功图数**（`SUM(images)`，账单口径）· **失败数**（健康度口径）；账号维度也记；**保留额度巡检**（120 分钟）+ 控制台显示「额度采集时间」 |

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
| **本文档** | **我们加的五个库的落地形态**：包名、函数签名、图谱、使用示例、逻辑细节 |
| `2026-12-04-gptimg2-v1-implementation.md` | ⚠️ **已作废**（在设计定稿前抢跑了）—— 定稿后重写 |

⚠️ **本文档与规格冲突时，以规格为准**（规格是已审过的），
并把冲突记下来回填到规格里 —— 目前已知的四处：

| # | 冲突 | 怎么改 |
|---|---|---|
| ① | 规格 §6.6 的 `RemoveByID` 在泛型队列里没法实现（`T` 没有 `ID` 字段） | 改成 `RemoveIf(pred)` + `accountpool.Pool.RemoveAccount(id)` 包装 |
| ② | 规格 §6.5.6 写「channel 有界 + 背压」，§6.6 写「队列用 mutex+Cond」 | **统一成队列库** —— worker 通道也是 `queue.Queue[T]`，容量 1024 |
| ③ | 规格 §6.9 写「退场时把出口记入『已跑过号』集合」 | **已删** —— D12 定稿：**出口可以共用**，没有「已跑过号」的集合、没有排除表 |
| ④ | 规格 §6.1 把 worker 通道叫「退场通道」 | **改名「状态通道」** —— D4 定稿：它也承载「成功写回 fresh」 |

⚠️ **另一处方向性的补充**（不是冲突，是规格没写的）：
规格 §3 定了「一号一 IP 一 指纹」，但**没有定「身份档案从哪来、谁造客户端」**
⇒ 本文档新增 `internal/identity`（§4.11）：**所有环节的客户端统一从账号行推身份档案来造**。
