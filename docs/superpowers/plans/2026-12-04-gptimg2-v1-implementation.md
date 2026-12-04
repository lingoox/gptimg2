> # ⚠️⚠️ 这份实现计划已经作废 —— 别照着它写代码
>
> **作废原因**：它是在设计定稿**之前**抢跑的（2026-12-04 上午），
> 之后设计又改了一轮又一轮（参考图链路 / 我们自己的下载 URL / `size`+`quality` 落地 /
> 远程 `image_url` / 上游云存储两段式 / 缓存开关 + 会话 ID 找回），
> **任务卡已经和最终设计对不上了**。
>
> ⭐ **但 §1「现状」里的「代码事实」仍然有效** —— 那些是对 gptrgtry worktree 的逐字阅读，
> 是搬迁时的事实依据，**值得留着**。
>
> ⭐ **要写实现，请先看最终设计**：
> - `docs/superpowers/specs/2026-12-03-gptimg2-v1-design.md`（整体规格）
> - `docs/superpowers/specs/2026-12-04-gptimg2-core-libs-design.md`（**实现的唯一依据**）
> - `docs/HANDOVER.md`（交接与现状）
>
> **新的实现计划待重写**（设计拍板后按最终设计重出）。

## 一、现状（**代码事实**，不是推测）

> 全部来自 `D:\lingoox_workspace\gptrgtry\.claude\worktrees\feature+p2-imgapi-fingerprint-templates` 的**逐字阅读**。

### 1.1 已经有的（搬过去就能用）

| 事实 | 位置 |
|---|---|
| ✅ **网关入口是齐的**（起笔时的错误认知已更正）：`cmd/gateway` 有 `serve` / `import` / `token` / `usage` 四个子命令，801 行 main + 4000+ 行测试 | `cmd/gateway/` |
| ✅ **`internal/gateway` 只有一个路由**：`POST /v1/images/generations`。**其它路径一律 404** —— `/healthz`、`/v1/usage` **都不存在** | `internal/gateway/server.go:147-157` |
| ✅ `gateway.AccountPool` 只有两个方法：`Acquire(ctx, candidates []int64) (pool.Lease, error)` / `Release(ctx, lease, trigger, params) (pool.Transition, error)` ⇒ **任何实现都能顶替 `pool.Scheduler`** | `internal/gateway/server.go:27-34` |
| ✅ `n>1` **是串行拆分**（`for i := 0; i < req.N; i++`），任一子请求失败 ⇒ 整个请求失败（不返部分成功），一个子请求只贡献 `res.Images[0]` | `internal/gateway/images.go:71-82` |
| ✅ `generateOnce` 归还时用 `context.WithoutCancel(ctx)`，且 `trigger`/`params` 是**闭包变量**（失败路径改写它，defer 读到最终值） | `internal/gateway/images.go:171-182` |
| ✅ 池侧**完全没有 token 过期时刻**：`pool.Account` 无相关字段、sqlite schema 无相关列、`SetTokens` 只收两个字符串、`RefreshOutcome` 只有 `AccessToken/RefreshToken/Dead/Reason` | `internal/pool/store.go:100-150`、`internal/pool/sqlite/schema.sql`、`internal/pool/refresh.go:49-58` |
| ✅ **sqlite 没有 migration 机制** —— 只有两条 `CREATE ... IF NOT EXISTS` ⇒ **老库加列不会自动生效**。⚠️ 但 gptimg2 是**新库** ⇒ 直接改 schema 即可，**不需要 migration** | `internal/pool/sqlite/` |
| ✅ sqlite `DefaultDSN = "file:accounts.db?_pragma=journal_mode(WAL)&_pragma=busy_timeout(5000)&_txlock=immediate"`，`db.SetMaxOpenConns(1)`，`WithTx` 嵌套直接报 `errNestedTx` | `internal/pool/sqlite/` |
| ✅ `pool.Store` 接口的**全部方法**在 `internal/pool/store.go:181-411`；sqlite 与 postgres 两套实现字面相同 | `internal/pool/store.go` |
| ✅ 状态机 `func (a Account) Step(t Trigger, p Params) (Transition, error)` 纯函数，13 个 Trigger + `Transition{Next,Until,CountForbidden,ReleaseLease,Reason}` | `internal/pool/state.go` |
| ✅ `errmap.Map(err) (pool.Trigger, pool.Params, bool)` —— 上游错误 ⇒ 池的触发；**额度排在策略之前** | `internal/pool/errmap/errmap.go` |
| ✅ `imgquota.NewClient(acc)`（账号 → 生图客户端的**唯一映射**）+ `imgquota.Prober.ProbeQuota`（查额度，`Remaining==nil` 表示未知、**不是 0**） | `internal/pool/imgquota/imgquota.go` |
| ✅ `authrefresh.Refresher.RefreshTokens` —— 续期；死因只有 `400 refresh_token_invalidated` / `400 invalid_grant` / `403 account_deactivated` | `internal/pool/authrefresh/authrefresh.go` |
| ✅ `register.Login(cfg register.Config) (*State, error)` —— **密码 + TOTP MFA 全在里面**（`VerifyPassword` → `MFAFactorID` → `IssueMFAChallenge` → `totp.Now` → `VerifyMFA` → `ExchangeToken`） | `internal/register/register.go` |
| ✅ `auth.TokenResponse{AccessToken, RefreshToken, IDToken, TokenType, ExpiresIn int, Scope}`；`auth.RefreshResponse{TokenResponse; EarliestRefreshAt int64}` | `internal/auth/auth.go`、`internal/auth/refresh.go` |
| ⚠️ **`register.Config` 没有 `Language`/`Timezone`/指纹模板字段** ⇒ `register.newClient` 只透传 `Proxy/UserAgent/SkipSO/DeviceID` ⇒ **auth 客户端永远 zh-CN + Asia/Shanghai** | `internal/register/register.go:249-257` |
| ⚠️ **TLS 画像硬编码 `profiles.Chrome_146`** —— tls-client v1.15.1 只提供 `chrome_144` / `chrome_146`，**没有 147/148** | `internal/httpclient/bogdanfinn/tls_client.go:32` |
| ⚠️ `browserfp.Template` 的 UA 字段名是 **`UA`**（不是 `UserAgent`）；模板库 12 条（win/mac/linux × chrome146/147/148），**append-only** | `internal/browserfp/templates.go` |
| ✅ `browserfp.Templates() []Template` / `TemplateByID(id) (*Template, bool)`；`Template{ID,Name,UA,Timezone,Profile}`，`Profile.Language` 也在里面 | `internal/browserfp/` |
| ✅ **cookie jar 是 per-client 的**（`NewStdClient` 每次新建 jar）⇒ 每个账号必须一个 `auth.Client`，**复用会串号** | `internal/httpclient/bogdanfinn/tls_client.go` |
| ✅ 代理层已有：`StickyProvider`/`StickyConfig{Endpoint,Identity,Platform,Account,Email,Token}`（身份进 URL 的**用户名**）、`EmailAllocator`（粘性，身份由邮箱哈希派生）、`PoolAllocator`、`FileProvider`、`APIProvider`、`StaticProvider`、`Pool`（探活 + 出口 IP 去重）、`LoadUsedIPs`/`SaveUsedIPs` | `internal/proxy/` |
| ⚠️ 代理层**缺**三样：`FuncProvider`（动态来源）、`FileAllocator`、**有序多源降级**（全仓 grep 零命中） | `internal/proxy/` |
| ✅ `proxy.AccountForEmail(email) = "acct-" + sha256(email)[:12]` ⇒ 同一 email 永远同一身份 | `internal/proxy/sticky.go:109` |
| ✅ `cliconf` 是「一行一个开关」的配置文件读取器（`-key=value` + `${ENV}` 展开），**没有 YAML** | `internal/cliconf/` |
| ✅ `cmd/gateway` 已有 `-config` 支持（走 cliconf），`openPoolStore` / `openTokenStore` / `openUsageStore` 三处「DSN 非空 ⇒ Postgres，否则 SQLite」 | `cmd/gateway/main.go:380-448` |
| ✅ `cmd/gateway` 的后台 worker：`pool.RefreshWorker` / `pool.QuotaChecker` / `pool.ExpiryScanner`，靠 **DB 维护租约**（`ClaimForMaintenance`）做互斥 | `cmd/gateway/worker.go`、`internal/pool/{refresh,quota,expiry}.go` |

### 1.2 缺的（v1 要做的）

| 缺口 | 现状 | v1 要做的 |
|---|---|---|
| **取号模型** | `pool.Scheduler` 每次取号查 DB + DB 租约 | `internal/hotpool`：内存队列出队 |
| **token 过期时刻** | 池侧完全没有 | 加列 + 加字段 + 加方法 |
| **续期的第二个事件源** | 只有「401 事件」 | 加「快过期就刷」的定时源 |
| **429 的归因** | `errmap` 直接给 `TriggerRateLimited` ⇒ `cooldown` | 每次 429 **先查额度**再定状态 |
| **worker 卡死** | 没有看门狗 | 心跳 + 就地重启 + 兜底退出 |
| **账号入场** | `cmd/gateway import` 只吃**已经带 token 的 JSONL** | 新增「清单 + 密码 + TOTP ⇒ 登录 ⇒ 落库」 |
| **配置** | 只有 flag + cliconf 的 `-key=value` | `config/gateway.yaml`（规格 §11） |
| **控制台** | 没有 Web 界面 | `internal/web` |
| **`/healthz` / `/v1/usage`** | 网关**没有这两个路由** | 加路由（`UsageQuerier` 已存在，只是没挂） |

---

## 二、决策

**L1 —— `cmd/gateway` 照抄，不重写。**
起笔时以为网关入口不存在，那是看 master 分支造成的错误认知。worktree 分支上 `cmd/gateway` 是齐的（serve/import/token/usage + 4000+ 行测试）。
⇒ **搬运 + 改壳**，不重写。`cmd/gptimg2` 从 `cmd/gateway` 改来，只加新子命令（`login`）与新装配。

**L2 —— 热池实现 `gateway.AccountPool`，网关层不改。**
`Acquire(ctx, candidates)` / `Release(ctx, lease, trigger, params)` 两个方法签名逐字照抄 `pool.Scheduler` ⇒ **换实现即换池**。
⇒ 装配处（`cmd/gateway/main.go:604` `buildServer`）把 `gateway.NewScheduler(poolStore, …)` 换成 `hotpool.New(poolStore, …)`，**网关包一行不改**。

**L3 —— `Release` 变成「纯内存状态机 + 异步落库」。**
网关的 `Release` 调用点在 `defer` 里，**返回值 `Transition` 被丢弃**（`internal/gateway/images.go:171-182`）⇒ 热池的 `Release` 可以：
1. 用 `lease.Account.Step(trigger, params)` **纯函数**算出 `Transition`（不碰 DB）；
2. 把「落库 + 后续动作」**投递**到 worker channel；
3. 立刻返回那个 `Transition`。
⇒ **请求线程不等 SQLite 写锁**（规格 §6.5）。

**L4 —— 状态落库全部走 worker channel，但「回队列」是同步的。**
`TriggerSuccess` / `TriggerContentPolicy` ⇒ **快照立刻推回内存队列**（内存操作，微秒级），同时投递「写回 fresh」。
⇒ 成功归还的号**不占着 DB 的 `in_use`**（异步写，几毫秒内追上）。

**L5 —— 队列元素是 `pool.Account` 的副本（快照），不是 id。**
取号不查 DB ⇒ 必须自带全部信息（token、指纹 id、device id、代理绑定、过期时刻）⇒ 直接用 `pool.Account` 值类型。
⚠️ 代价：token 续期后**队列里那份快照是旧的** ⇒ 续期成功后要把**新快照推回队列**（L4 的推回 + 新 token）。

**L6 —— token 过期时刻：加三列，不动 `SetTokens` 签名。**
`pool.Store` 是接口，sqlite + postgres 两套实现 + `pooltest` 契约套件都依赖它。
⇒ **加方法**（`SetTokenExpiry`）而不是**改签名**（`SetTokens`）：改动面从「接口 + 2 实现 + 所有调用点」缩到「接口 + 2 实现」。
⚠️ 新库不需要 migration（1.1 已确认 sqlite 无 migration 机制，但 gptimg2 是新库 ⇒ 直接改 schema）。

**L7 —— 过期时刻怎么算。**

| 列 | 算法 | 依据 |
|---|---|---|
| `access_token_expires_at` | 签发时刻 + `expires_in`（实测 864000 秒 = 10 天） | `auth.TokenResponse.ExpiresIn` |
| `refresh_token_earliest_refresh_at` | refresh 响应的 `earliest_refresh_at`（服务端 now + 9 天） | `auth.RefreshResponse.EarliestRefreshAt` |
| `refresh_token_expires_at` | 签发时刻 + 10 天（保守估算，与 access token 同量级） | 规格 §6.10 |

⚠️ **access_token 的 JWT claim 里没有 `exp`**（抓包记录）⇒ **不能靠解 JWT 算过期**，必须靠 `expires_in`。

**L8 —— 单一续期通道 + 单一消费者 + 消费时二次判定。**
⚠️ **refresh token 每次使用都轮换、旧值立刻失效** ⇒ 两个 worker 同时 refresh 同一个号 ⇒ 一个成功一个 `invalid_grant` ⇒ **「失败」的那个把好号标成 `dead`**。
⇒ 单通道 + 单消费者 ⇒ 物理上不可能并发。
⇒ 巡查与 401 可能把同一个 id 塞两次 ⇒ 消费时**重读 DB 再判**：状态不是 `need_refresh` 且 token 也不快过期 ⇒ 跳过。

**L9 —— 401 的写序：先落库，后回队列。**
refresh 成功后**立刻**在一个事务里写 `access_token` / `refresh_token` / 三个过期时刻 / `status=fresh`，**然后**才更新队列快照、才把号推回队列。
⚠️ 崩在「refresh 成功」与「落库」之间 ⇒ 新 token 丢了、旧 refresh token 已失效 ⇒ **这个号救不回来**。
⇒ 先落库 ⇒ 崩了也还在库里，启动复位能捞回来。（规格 §6.5.3）

**L10 —— 429：每次都查额度再定状态。**
`TriggerRateLimited` ⇒ 退场 worker 里 `ProbeQuota`：
- `Remaining == nil`（上游没报数）⇒ 按「额度未知」处理 ⇒ **落 `fresh`**（别把健康号当额度用完下架 —— 这是 gptrgtry 账本里最贵的一类误判）；
- `*Remaining == 0` ⇒ `quota_exhausted`（`until = ResetAt`）；
- `*Remaining > 0` ⇒ **`fresh`**（号没问题，正常落库，等取号器来取）。
⚠️ 「额度正常就放回」不会死循环：归还时 `used_count` 已 +1 ⇒ 补货器按 `used_count` 升序捞 ⇒ 它排到后面去了。

**L11 —— worker 卡死：先就地重启，重启不了才退出（策略 c）。**
| 措施 | 做法 |
|---|---|
| 单任务超时 | 续期 30s / 退场 10s / 查额度 15s ⇒ 单个任务卡不住循环 |
| 看门狗 | worker 每轮写心跳；看门狗每 10s 检查，超 60s 无心跳 ⇒ **取消旧循环 + 等它退出（≤10s）+ 起新循环**；连续 3 次退不出 ⇒ `os.Exit(1)` |
| 通道有界 | 容量 1024；满了 ⇒ **丢弃 + 计数告警**，**绝不阻塞请求线程** |
| 孤儿清理 | 巡查职责①（比对集 = `queued ∪ inFlight`） |

⚠️ **就地重启必须「先停旧的再起新的」** —— 两个消费者同时消费同一个 channel 会让旧世代偷走一条任务。

**L12 —— 巡查：5s 一轮，每轮 ≤5 条，三件事。**
① 清孤儿（DB `in_use` 但不在 `queued ∪ inFlight` 里 ⇒ 复位 `fresh`）；② 找待续期（token 剩余 < 24h ⇒ 投续期通道）；③ 到期回池（`status_until` 已到 ⇒ 回 `fresh`）。
⚠️ ②**不能省**：躺着没被用过的号没有 401 事件源 ⇒ 不主动刷就是**静默过期**（10 天后池子变成死号坟场）。

**L13 —— 代理来源改成「有序链」。**
`proxy.OrderedSource` 按配置顺序尝试：`ipv6` → `resin` → `file`；某个源不可用（配错 / 探不通 / 分配不到）就退到下一个。
⇒ 动态源（resin / v6）用 `proxy.FuncSource`（函数直接生成代理链接），静态源（file）用已有的 `FileProvider` + `Pool` + `PoolAllocator`。
⚠️ **身份前缀**：resin 用 `{platform}.acct-<hash>`、v6 用 `s-<hash>` ⇒ `StickyConfig` 加 `AccountPrefix`（默认 `acct-`）。

**L14 —— TLS 画像固定 `Chrome_146`，不为「UA 与 TLS 一致」加参数。**
tls-client v1.15.1 只有 `chrome_144` / `chrome_146`；模板库里有 146/147/148 三档。
⇒ Chrome 146→148 的 ClientHello 变化极小，**用 146 的 JA3 配 148 的 UA 在真实世界里是常态** ⇒ 强行凑「严格一致」反而要动 `bogdanfinn` / `imgapi` 两个包，收益为零。
⇒ **但「注册域与生图域用同一个模板的 UA」是硬要求**（L15）。

**L15 —— 扩 `register.Config`：加 `Language` / `Languages` / `Timezone`。**
现状 `register.newClient` 只透传 `Proxy/UserAgent/SkipSO/DeviceID` ⇒ **auth 客户端永远 zh-CN + Asia/Shanghai**，而模板可能是 en-US + America/New_York ⇒ **UA 说英文、Accept-Language 说中文** ⇒ 自相矛盾。
⇒ 加三个字段并透传给 `auth.Config`（**零值 ⇒ 行为与从前一字不差**，向后兼容）。

**L16 —— 清单格式两种都支持。**
- 分隔符：`email----password----totp_secret`（沿用 gptrgtry 的 `----` 习惯）
- JSONL：`{"email":"…","password":"…","totp_secret":"…"}`
⇒ 自动判别：行首是 `{` ⇒ JSONL；否则分隔符。
⚠️ **清单是凭据文件** —— 只从路径读，错误文本里**不回显行内容**（照 `pool.parseRecords` 的做法）。

**L17 —— 登录并发默认 2，可配到 4。**
每个号一个出口 + 一个 `auth.Client`（cookie jar 独立）。并发太高 ⇒ 同时撞风控。
⚠️ **同一个号不重复登录** —— 二次登录会吊销前一次 session 的 token。

**L18 —— 配置用 YAML + `${ENV}` 展开，新增 `gopkg.in/yaml.v3` 依赖。**
规格 §11 写的是 `config/gateway.yaml`。现有的 `cliconf` 是「一行一个开关」，**表达不了 `proxy.sources` 这种有序嵌套列表** ⇒ 用 YAML。
⚠️ 敏感项（代理口令、网关 token、管理密钥、DSN）**只走 `${ENV}`**，配置文件里不落明文。

**L19 —— 控制台用 `embed` 内嵌静态页，JSON API 驱动，无前端构建。**
管理接口用**独立的管理令牌**鉴权（与对外访问令牌分开）⇒ 泄了控制台令牌不等于泄了生图令牌。

**L20 —— `n>1` 保持串行，不改。**
现状就是串行（`images.go:74`），规格没要求并发，且**并发会让「一个号同时干两单」的风险出现** —— 与「一个账号同时只服务一个请求」的契约冲突。
⇒ v1 不动。

---
## 三、任务清单

**依赖顺序**（严格按此顺序做，前一个阶段不绿不做下一个）：

```
阶段 0 底座 ──▶ 阶段 1 代理库 ──▶ 阶段 2 账号入场 ──▶ 阶段 3 热池与生图闭环 ──▶ 阶段 4 最小控制台
  T0.1 T0.2      T1.1               T2.1 T2.2 T2.3      T3.1 … T3.8              T4.1 T4.2 T4.3
```

**每个任务的完成判据都是同一个**：`go build ./... && go vet ./... && go test ./... -count=1` 全绿，且该任务自己的新测试为绿。

---

### Task 0.1 —— 建仓 + 搬库 + 改 import 路径

**Files:**
- Create: `go.mod`、`go.sum`
- Create: `internal/<22 个包>`（从来源仓库整目录拷贝，**含 `_test.go`**）
- Modify: 拷贝进来的每个 `.go` 文件的 import 路径

**Interfaces:**
- Consumes: 来源仓库 `D:\lingoox_workspace\gptrgtry\.claude\worktrees\feature+p2-imgapi-fingerprint-templates\internal\{auth,browserfp,cliconf,control,fingerprint,gateway,httpclient,imgapi,mailbox,pgdsn,pkce,pool,prooftoken,proxy,register,sentinel,so,token,totp,turnstile,usage,util}`
- Produces: 一个能 `go build ./... && go test ./...` 全绿的模块 `gptimg2`，`internal/pool` / `internal/gateway` / `internal/proxy` 等包**逐字可用**

- [ ] **Step 1: 确认目标目录干净、模块名就位**

```bash
cd "D:/new-coding-workspace/gptimg2"
cat go.mod 2>/dev/null || echo "NO go.mod yet"
git log --oneline | head -3
```

期望：`go.mod` 不存在（只有 `docs/` 已在版本库里）。

- [ ] **Step 2: 写 `go.mod`**

模块名 `gptimg2`，Go 版本与来源仓库一致（`go 1.25.0`）。

```
module gptimg2

go 1.25.0

require (
	github.com/bogdanfinn/fhttp v0.6.8
	github.com/bogdanfinn/tls-client v1.15.1
	github.com/google/uuid v1.6.0
	github.com/jackc/pgx/v5 v5.13.0
	github.com/pkoukk/tiktoken-go v0.1.8
	modernc.org/sqlite v1.38.2
)
```

⚠️ **先只写 `require` 的直接依赖**，`go mod tidy` 会补齐 indirect。

- [ ] **Step 3: 拷贝 21 个包（含子目录与测试文件）**

```bash
SRC="D:/lingoox_workspace/gptrgtry/.claude/worktrees/feature+p2-imgapi-fingerprint-templates/internal"
DST="D:/new-coding-workspace/gptimg2/internal"
mkdir -p "$DST"
for p in auth browserfp cliconf control fingerprint gateway httpclient imgapi mailbox pgdsn pkce pool prooftoken proxy register sentinel so token totp turnstile usage util; do
  cp -r "$SRC/$p" "$DST/"
done
ls "$DST"
```

⚠️ **必须带 `_test.go`** —— 搬过来的第一件事是「测试全绿」，那些测试就是搬运正确性的主要保证。

- [ ] **Step 4: 改 import 路径**

```bash
cd "D:/new-coding-workspace/gptimg2"
grep -rl 'gptrgtry/internal' internal | xargs sed -i 's#gptrgtry/internal#gptimg2/internal#g'
grep -rn 'gptrgtry' internal --include='*.go' | head
```

期望：最后一条命令**无输出**。

⚠️ 若有 `gptrgtry` 出现在**注释或字符串**里（例如 Postgres 默认 DSN `postgres://postgres@127.0.0.1:5432/gptrgtry?sslmode=disable`），**一并改掉** —— 那是数据库名，改成 `gptimg2` 保持一致。

- [ ] **Step 5: 解析依赖并编译**

```bash
cd "D:/new-coding-workspace/gptimg2"
go mod tidy
go build ./... 2>&1 | head -40
```

⚠️ `go mod tidy` 会把 `tiktoken-go` 之类的**没人用的依赖删掉** —— 那是好事（少一个依赖）。若它被 `internal/imgapi` 用着，`tidy` 会保留。

- [ ] **Step 6: 跑既有测试**

```bash
cd "D:/new-coding-workspace/gptimg2"
go vet ./... 2>&1 | head -20
go test ./... -count=1 2>&1 | tail -40
```

⚠️ **这一步必须全绿**。若某个包的测试红，先查是不是 `core.autocrlf` 造成的行尾问题（`git show :<file> | gofmt -d` 看索引里的格式），**不要改测试内容去迁就**。
⚠️ `internal/pool/postgres` 的测试需要 Postgres —— 若它默认 skip，保留 skip（v1 不跑 Postgres）。

- [ ] **Step 7: 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
git add go.mod go.sum internal
git commit -m "feat(base): 从 gptrgtry worktree 搬入 21 个包并改模块名

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

⚠️ **显式路径提交，绝不 `git add -A`**（`docs/` 已经提交过，别把别的混进来）。

---

### Task 0.2 —— 搬 `cmd/gateway` / `cmd/control`，改壳成 `cmd/gptimg2`

**Files:**
- Create: `cmd/gptimg2/{main.go,import.go,token.go,usage.go,worker.go}` + 对应 `_test.go`
- Create: `cmd/control/{main.go,main_test.go}`
- Modify: `cmd/gptimg2/main.go` 的 `package main` 注释与用法文案

**Interfaces:**
- Consumes: Task 0.1 的 `internal/gateway`、`internal/pool`、`internal/token`、`internal/usage`、`internal/control`
- Produces: `cmd/gptimg2` 二进制，四个子命令 `serve` / `import` / `token` / `usage` 可用；`cmd/control` 可用

- [ ] **Step 1: 拷贝两个 cmd 目录**

```bash
SRC="D:/lingoox_workspace/gptrgtry/.claude/worktrees/feature+p2-imgapi-fingerprint-templates/cmd"
DST="D:/new-coding-workspace/gptimg2/cmd"
mkdir -p "$DST"
cp -r "$SRC/gateway" "$DST/gptimg2"
cp -r "$SRC/control" "$DST/control"
ls "$DST/gptimg2"
```

- [ ] **Step 2: 改 import 路径 + 程序名文案**

```bash
cd "D:/new-coding-workspace/gptimg2"
grep -rl 'gptrgtry/internal' cmd | xargs sed -i 's#gptrgtry/internal#gptimg2/internal#g'
grep -rn 'gptrgtry' cmd --include='*.go' | head
```

⚠️ `cmd/gptimg2/main.go` 的用法文案里写着程序名（`flag` 的 `Usage`），改成 `gptimg2`。
⚠️ **`cmd/gptimg2/main_test.go` 里可能断言了用法文案** —— 改了文案要同步改断言（这是「搬运 + 改名」的必要改动，不是重构）。

- [ ] **Step 3: 编译 + 跑测试**

```bash
cd "D:/new-coding-workspace/gptimg2"
go build ./... && go vet ./... && go test ./cmd/... -count=1 2>&1 | tail -20
```

- [ ] **Step 4: 手工验证能起来**

```bash
cd "D:/new-coding-workspace/gptimg2"
go run ./cmd/gptimg2 -h 2>&1 | head -20
```

期望：打印四个子命令的用法，退出码 2（`errUsage`）。

- [ ] **Step 5: 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
git add cmd
git commit -m "feat(cli): 搬入 cmd/gateway 与 cmd/control,改壳为 cmd/gptimg2

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 0.3 —— `internal/config`：YAML 配置 + `${ENV}` 展开

**Files:**
- Create: `internal/config/config.go`
- Create: `internal/config/config_test.go`
- Create: `config/gateway.example.yaml`
- Modify: `go.mod` / `go.sum`（新增 `gopkg.in/yaml.v3`）

**Interfaces:**
- Consumes: `internal/cliconf`（复用它的 `ExpandEnv`）
- Produces:
  ```go
  package config

  type Config struct { Server ServerConfig; Storage StorageConfig; Accounts AccountsConfig;
      Proxy ProxyConfig; Limits LimitsConfig; Whitelist WhitelistConfig; Quota QuotaConfig;
      Pool PoolConfig; Worker WorkerConfig; Admin AdminConfig }

  func Load(path string) (Config, error)
  func (c Config) Validate() error
  ```
  各子结构体的字段**逐字照抄规格 §11 的 YAML 键名**（`yaml:"..."` tag）。

- [ ] **Step 1: 加依赖**

```bash
cd "D:/new-coding-workspace/gptimg2"
go get gopkg.in/yaml.v3@v3.0.1
```

- [ ] **Step 2: 写失败测试**

`internal/config/config_test.go`：

```go
package config

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestLoad展开环境变量并解析嵌套(t *testing.T) {
	t.Setenv("GPTIMG2_TEST_TOKEN", "s3cret")
	dir := t.TempDir()
	path := filepath.Join(dir, "gateway.yaml")
	body := "server:\n  port: 9090\nproxy:\n  sources:\n    - type: ipv6\n      token: \"${GPTIMG2_TEST_TOKEN}\"\n"
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	cfg, err := Load(path)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if cfg.Server.Port != 9090 {
		t.Fatalf("端口 = %d, 想要 9090", cfg.Server.Port)
	}
	if len(cfg.Proxy.Sources) != 1 || cfg.Proxy.Sources[0].Type != "ipv6" {
		t.Fatalf("来源没解析出来: %+v", cfg.Proxy.Sources)
	}
	if cfg.Proxy.Sources[0].Token != "s3cret" {
		t.Fatalf("环境变量没展开: %q", cfg.Proxy.Sources[0].Token)
	}
}

func TestLoad缺环境变量报错且不回显值(t *testing.T) {
	os.Unsetenv("GPTIMG2_MISSING")
	dir := t.TempDir()
	path := filepath.Join(dir, "gateway.yaml")
	if err := os.WriteFile(path, []byte("admin:\n  token: \"${GPTIMG2_MISSING}\"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	_, err := Load(path)
	if err == nil {
		t.Fatal("缺环境变量时应当报错")
	}
}
```

- [ ] **Step 3: 跑测试确认失败**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/config/... -count=1
```

期望：`FAIL`，报 `undefined: Load`。

- [ ] **Step 4: 写实现**

`internal/config/config.go`（结构体字段照抄规格 §11，示例）：

```go
// Package config 读服务配置。
//
// ⚠️ **敏感项只走环境变量** —— 配置文件里写 ${NAME},由 Load 在解析前展开。
package config

import (
	"errors"
	"fmt"
	"os"

	"gopkg.in/yaml.v3"

	"gptimg2/internal/cliconf"
)

type Config struct {
	Server    ServerConfig    `yaml:"server"`
	Storage   StorageConfig   `yaml:"storage"`
	Accounts  AccountsConfig  `yaml:"accounts"`
	Proxy     ProxyConfig     `yaml:"proxy"`
	Limits    LimitsConfig    `yaml:"limits"`
	Whitelist WhitelistConfig `yaml:"whitelist"`
	Quota     QuotaConfig     `yaml:"quota"`
	Pool      PoolConfig      `yaml:"pool"`
	Worker    WorkerConfig    `yaml:"worker"`
	Admin     AdminConfig     `yaml:"admin"`
}

type ServerConfig struct {
	Port       int    `yaml:"port"`
	PublicBase string `yaml:"public_base"`
}

type StorageConfig struct {
	SQLite    string `yaml:"sqlite"`
	ImagesDir string `yaml:"images_dir"`
}

// ProxySource 是一个代理来源。
//
// ⚠️ **顺序有意义** —— 前一个源不可用就退到下一个(规格 §4.2)。
type ProxySource struct {
	Type     string `yaml:"type"`
	URL      string `yaml:"url"`
	Token    string `yaml:"token"`
	Platform string `yaml:"platform"`
	Path     string `yaml:"path"`
	Identity string `yaml:"identity"`
}

type ProxyConfig struct {
	Sources []ProxySource `yaml:"sources"`
}

type LimitsConfig struct {
	Rate  float64 `yaml:"rate"`
	Burst int     `yaml:"burst"`
}

type WhitelistConfig struct {
	Mode  string   `yaml:"mode"`
	CIDRs []string `yaml:"cidrs"`
}

type QuotaConfig struct {
	CheckInterval        string `yaml:"check_interval"`
	RefreshInterval      string `yaml:"refresh_interval"`
	ExpiryScanInterval   string `yaml:"expiry_scan_interval"`
}

type PoolConfig struct {
	Concurrency        int    `yaml:"concurrency"`
	ResidentRatio      int    `yaml:"resident_ratio"`
	RefillInterval     string `yaml:"refill_interval"`
	RefillBackoffMax   string `yaml:"refill_backoff_max"`
	TokenRefreshBefore string `yaml:"token_refresh_before"`
	TokenTTLMargin     string `yaml:"token_ttl_margin"`
	ImportConcurrency  int    `yaml:"import_concurrency"`
}

type WorkerConfig struct {
	RefreshTimeout       string `yaml:"refresh_timeout"`
	RetireTimeout        string `yaml:"retire_timeout"`
	QuotaCheckTimeout    string `yaml:"quota_check_timeout"`
	ChannelSize          int    `yaml:"channel_size"`
	InspectorInterval    string `yaml:"inspector_interval"`
	InspectorBatch       int    `yaml:"inspector_batch"`
	WatchdogInterval     string `yaml:"watchdog_interval"`
	WatchdogTimeout      string `yaml:"watchdog_timeout"`
	WatchdogRestartLimit int    `yaml:"watchdog_restart_limit"`
}

type AdminConfig struct {
	// Token 是控制台的管理令牌;只走 ${ADMIN_TOKEN},不落明文。
	Token string `yaml:"token"`
}

// Load 读配置并展开环境变量。
//
// ⚠️ **先展开 ${ENV} 再解析 YAML** —— 展开只改字符串,不影响结构。
func Load(path string) (Config, error) {
	var cfg Config
	raw, err := os.ReadFile(path)
	if err != nil {
		return cfg, fmt.Errorf("读配置文件: %w", err)
	}
	expanded, err := cliconf.ExpandEnv(string(raw))
	if err != nil {
		return cfg, fmt.Errorf("展开配置里的环境变量: %w", err)
	}
	if err := yaml.Unmarshal([]byte(expanded), &cfg); err != nil {
		return cfg, fmt.Errorf("解析配置文件: %w", err)
	}
	return cfg, nil
}
```

⚠️ **错误文本里不许出现展开后的值** —— `cliconf.ExpandEnv` 的错误只报变量名，不报值（用它就是为了这个）。

- [ ] **Step 5: 写 `config/gateway.example.yaml`**

照抄规格 §11 的 YAML，**所有敏感项写 `${NAME}`**：

```yaml
server:   { port: 8080, public_base: "" }
storage:  { sqlite: "./data/gptimg2.db", images_dir: "./data/images" }
accounts: { list: "./data/accounts.txt", format: "auto" }
proxy:
  sources:
    - type: ipv6
      url: "http://127.0.0.1:33300"
      token: "${V6_TOKEN}"
    - type: resin
      url: "http://127.0.0.1:33300"
      platform: "US"
      token: "${RESIN_TOKEN}"
    - type: file
      path: "./data/proxies.txt"
limits:  { rate: 2, burst: 5 }
whitelist: { mode: "off", cidrs: [] }
quota:   { check_interval: "120m", refresh_interval: "30m", expiry_scan_interval: "60s" }
pool:
  concurrency: 10
  resident_ratio: 3
  refill_interval: "1s"
  refill_backoff_max: "30s"
  token_refresh_before: "24h"
  token_ttl_margin: "5m"
  import_concurrency: 2
worker:
  refresh_timeout: "30s"
  retire_timeout: "10s"
  quota_check_timeout: "15s"
  channel_size: 1024
  inspector_interval: "5s"
  inspector_batch: 5
  watchdog_interval: "10s"
  watchdog_timeout: "60s"
  watchdog_restart_limit: 3
admin:
  token: "${ADMIN_TOKEN}"
```

- [ ] **Step 6: 跑测试 + 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/config/... -count=1 && go build ./... && go vet ./...
git add go.mod go.sum internal/config config
git commit -m "feat(config): YAML 配置 + 环境变量展开

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 1.1 —— 代理库：身份前缀 + 动态来源 + 有序多源

**Files:**
- Create: `internal/proxy/func.go`
- Create: `internal/proxy/ordered.go`
- Create: `internal/proxy/func_test.go`
- Create: `internal/proxy/ordered_test.go`
- Modify: `internal/proxy/sticky.go`（`StickyConfig` 加 `AccountPrefix`）

**Interfaces:**
- Consumes: `internal/proxy` 现有的 `Normalize`、`StickyConfig`、`EmailAllocator`、`PoolAllocator`
- Produces:
  ```go
  package proxy

  // Source 是「能给某个账号分配一条代理」的能力。
  type Source interface {
      Allocate(ctx context.Context, email string) (proxyURL string, identity string, err error)
  }

  // FuncSource 是一个「用函数现场生成代理链接」的来源。
  type FuncSource struct{ ... }
  func NewFuncSource(name string, fn func(ctx context.Context, email string) (string, string, error)) *FuncSource
  func (s *FuncSource) Allocate(ctx context.Context, email string) (string, string, error)

  // OrderedSource 是有序的来源链。
  type OrderedSource struct{ ... }
  func NewOrderedSource(sources ...Source) *OrderedSource
  func (o *OrderedSource) Allocate(ctx context.Context, email string) (string, string, error)

  // AccountForEmailWithPrefix 是带前缀的账号身份派生。
  func AccountForEmailWithPrefix(email, prefix string) string
  ```
  ⚠️ `EmailAllocator` 与 `PoolAllocator` **已经**满足 `Source`（方法名与签名逐字相同）⇒ **不需要改它们**。

- [ ] **Step 1: 写失败测试**

`internal/proxy/ordered_test.go`：

```go
package proxy

import (
	"context"
	"errors"
	"testing"
)

type fakeSource struct {
	url   string
	err   error
	calls int
}

func (f *fakeSource) Allocate(ctx context.Context, email string) (string, string, error) {
	f.calls++
	if f.err != nil {
		return "", "", f.err
	}
	return f.url, "id-" + email, nil
}

func TestOrderedSource前一个失败退到下一个(t *testing.T) {
	bad := &fakeSource{err: errors.New("源不可用")}
	good := &fakeSource{url: "http://1.2.3.4:8080"}
	chain := NewOrderedSource(bad, good)
	url, id, err := chain.Allocate(context.Background(), "a@example.com")
	if err != nil {
		t.Fatalf("Allocate: %v", err)
	}
	if url != "http://1.2.3.4:8080" {
		t.Fatalf("url = %q", url)
	}
	if id != "id-a@example.com" {
		t.Fatalf("id = %q", id)
	}
	if bad.calls != 1 || good.calls != 1 {
		t.Fatalf("调用次数不对: bad=%d good=%d", bad.calls, good.calls)
	}
}

func TestOrderedSource全挂时报错且不带邮箱(t *testing.T) {
	chain := NewOrderedSource(&fakeSource{err: errors.New("源一挂了")}, &fakeSource{err: errors.New("源二挂了")})
	_, _, err := chain.Allocate(context.Background(), "secret@example.com")
	if err == nil {
		t.Fatal("全挂时应当报错")
	}
	if got := err.Error(); contains(got, "secret@example.com") {
		t.Fatalf("错误文本里带了邮箱: %s", got)
	}
}

func contains(s, sub string) bool {
	return len(s) >= len(sub) && (func() bool {
		for i := 0; i+len(sub) <= len(s); i++ {
			if s[i:i+len(sub)] == sub {
				return true
			}
		}
		return false
	})()
}
```

`internal/proxy/func_test.go`：

```go
package proxy

import (
	"context"
	"testing"
)

func TestFuncSource现场生成链接并规范化(t *testing.T) {
	src := NewFuncSource("v6", func(ctx context.Context, email string) (string, string, error) {
		return "1.2.3.4:8080", "s-" + email, nil
	})
	url, id, err := src.Allocate(context.Background(), "a@example.com")
	if err != nil {
		t.Fatalf("Allocate: %v", err)
	}
	if url != "http://1.2.3.4:8080" {
		t.Fatalf("url = %q, 想要补上 http:// 之后的形态", url)
	}
	if id != "s-a@example.com" {
		t.Fatalf("id = %q", id)
	}
}
```

- [ ] **Step 2: 跑测试确认失败**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/proxy/... -count=1
```

期望：`FAIL`，报 `undefined: NewOrderedSource` / `undefined: NewFuncSource`。

- [ ] **Step 3: 写 `internal/proxy/func.go`**

```go
package proxy

import (
	"context"
	"errors"
	"strings"
)

// FuncSource 是一个「用函数现场生成代理链接」的来源。
//
// ⚠️ **为什么要有它** —— 粘性网关(resin / v6-proxy)的代理链接是**按账号现场算出来的**,
// 不是一份静态清单 ⇒ 用一个函数表达最直接,也最容易测。
//
// ⚠️ **函数的 error 里不许带凭据** —— 口令 / 邮箱 / token 一律不许出现。
type FuncSource struct {
	name string
	fn   func(ctx context.Context, email string) (proxyURL string, identity string, err error)
}

// NewFuncSource 造一个动态来源。
func NewFuncSource(name string, fn func(ctx context.Context, email string) (string, string, error)) *FuncSource {
	return &FuncSource{name: name, fn: fn}
}

// Name 是这个来源的名字(进错误文本与日志)。
func (s *FuncSource) Name() string {
	if s == nil {
		return ""
	}
	return s.name
}

// Allocate 现场生成一条代理绑定。
func (s *FuncSource) Allocate(ctx context.Context, email string) (string, string, error) {
	if s == nil || s.fn == nil {
		return "", "", errors.New("proxy: 动态来源没有生成函数")
	}
	if err := ctx.Err(); err != nil {
		return "", "", err
	}
	raw, identity, err := s.fn(ctx, email)
	if err != nil {
		return "", "", err
	}
	if strings.TrimSpace(raw) == "" {
		return "", "", errors.New("proxy: 动态来源生成的是空地址")
	}
	norm, err := Normalize(raw)
	if err != nil {
		return "", "", err
	}
	return norm, identity, nil
}
```

- [ ] **Step 4: 写 `internal/proxy/ordered.go`**

```go
package proxy

import (
	"context"
	"errors"
	"fmt"
	"strings"
)

// Source 是「能给某个账号分配一条代理」的能力。
//
// ⚠️ **与 pool.ProxyAllocator 同形** —— 签名逐字相同 ⇒ EmailAllocator /
// PoolAllocator 不用改一行就满足它。
type Source interface {
	Allocate(ctx context.Context, email string) (proxyURL string, identity string, err error)
}

// OrderedSource 是有序的来源链。
//
// ⚠️ **顺序有意义** —— 前一个源不可用就退到下一个(规格 §4.2:ipv6 → resin → file)。
// ⚠️ **错误文本里只有源的名字** —— 不带邮箱、不带代理地址、不带口令。
type OrderedSource struct {
	sources []Source
}

// NewOrderedSource 造一条有序来源链。
func NewOrderedSource(sources ...Source) *OrderedSource {
	return &OrderedSource{sources: sources}
}

// Len 是链里有多少个源。
func (o *OrderedSource) Len() int {
	if o == nil {
		return 0
	}
	return len(o.sources)
}

// Allocate 按顺序试每个源;第一个成功的就返回它的绑定。
//
// ⚠️ **全部失败才报错** —— 一个源挂了就退到下一个,不是整个链作废。
func (o *OrderedSource) Allocate(ctx context.Context, email string) (string, string, error) {
	if o == nil || len(o.sources) == 0 {
		return "", "", errors.New("proxy: 代理来源链是空的")
	}
	var reasons []string
	for _, src := range o.sources {
		if src == nil {
			continue
		}
		if err := ctx.Err(); err != nil {
			return "", "", err
		}
		url, identity, err := src.Allocate(ctx, email)
		if err == nil && strings.TrimSpace(url) != "" {
			return url, identity, nil
		}
		reasons = append(reasons, sourceName(src))
	}
	return "", "", fmt.Errorf("proxy: 所有代理来源都不可用(%s)", strings.Join(reasons, ", "))
}

// sourceName 给源起个能进错误文本的名字。
//
// ⚠️ **名字里不许有凭据** —— 只用类型名与自定义名。
func sourceName(src Source) string {
	if n, ok := src.(interface{ Name() string }); ok {
		if name := strings.TrimSpace(n.Name()); name != "" {
			return name
		}
	}
	return fmt.Sprintf("%T", src)
}
```

- [ ] **Step 5: 给 `StickyConfig` 加 `AccountPrefix`**

`internal/proxy/sticky.go`：

```go
type StickyConfig struct {
	// ...原有字段不动...

	// AccountPrefix 是账号身份的前缀;留空 ⇒ "acct-"。
	//
	// ⚠️ **为什么需要它** —— resin 的身份是 "{platform}.{account}",
	// 而 v6-proxy 的身份是 "s-<hash>";两者派生方式一样、**前缀不一样**。
	// ⇒ 用一个前缀字段表达差异,比造两个 provider 便宜得多。
	AccountPrefix string
}
```

并把 `renderIdentity` 里的账号派生改成走新函数：

```go
// AccountForEmailWithPrefix 是带前缀的账号身份派生。
//
// ⚠️ **前缀不进哈希** —— 哈希只算邮箱,前缀只拼在前面。
// ⇒ 同一个邮箱在两个不同前缀下是两个身份,但哈希部分一致(便于排查)。
func AccountForEmailWithPrefix(email, prefix string) string {
	if prefix == "" {
		prefix = "acct-"
	}
	return prefix + hexPrefix(sha256.Sum256([]byte(strings.ToLower(strings.TrimSpace(email)))))
}
```

⚠️ **保留 `AccountForEmail(email)` 不删**（它等于 `AccountForEmailWithPrefix(email, "acct-")`），已有可能的外部引用；让前者调后者。

- [ ] **Step 6: 跑测试**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/proxy/... -count=1 && go build ./... && go vet ./...
```

⚠️ 改 `renderIdentity` 后，**既有 sticky 测试可能挂了** —— 既有测试若断言了 `acct-` 前缀，改成调 `AccountForEmailWithPrefix` 后应仍通过；若挂了，先看是不是真的行为变了（默认前缀仍是 `acct-` ⇒ 不该变）。

- [ ] **Step 7: 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
git add internal/proxy
git commit -m "feat(proxy): 动态来源 FuncSource + 有序多源 OrderedSource + 身份前缀

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---
### Task 2.1 —— `internal/importer`：账号清单解析（两种格式）

**Files:**
- Create: `internal/importer/parse.go`
- Create: `internal/importer/parse_test.go`

**Interfaces:**
- Consumes: 无（纯解析）
- Produces:
  ```go
  package importer

  // Entry 是一行账号。
  type Entry struct {
      Email      string
      Password   string
      TOTPSecret string
  }

  // FormatAuto 让 Parse 按内容自动判别格式。
  const FormatAuto = "auto"

  // Parse 读清单并解析。
  //
  // ⚠️ **错误文本里没有行内容** —— 清单是凭据文件。
  func Parse(r io.Reader, format string) ([]Entry, error)
  ```

- [ ] **Step 1: 写失败测试**

`internal/importer/parse_test.go`：

```go
package importer

import (
	"strings"
	"testing"
)

func TestParse分隔符格式(t *testing.T) {
	body := "a@example.com----pw1----TOTPA\n\nb@example.com----pw2----TOTPB\n"
	entries, err := Parse(strings.NewReader(body), FormatAuto)
	if err != nil {
		t.Fatalf("Parse: %v", err)
	}
	if len(entries) != 2 {
		t.Fatalf("条数 = %d, 想要 2", len(entries))
	}
	if entries[0].Email != "a@example.com" || entries[0].Password != "pw1" || entries[0].TOTPSecret != "TOTPA" {
		t.Fatalf("第一条解析错了: %+v", entries[0])
	}
}

func TestParseJSONL格式(t *testing.T) {
	body := `{"email":"a@example.com","password":"pw1","totp_secret":"TOTPA"}` + "\n"
	entries, err := Parse(strings.NewReader(body), FormatAuto)
	if err != nil {
		t.Fatalf("Parse: %v", err)
	}
	if len(entries) != 1 || entries[0].Email != "a@example.com" {
		t.Fatalf("解析错了: %+v", entries)
	}
}

func TestParse坏行报错且不回显行内容(t *testing.T) {
	body := "a@example.com----pw1\n"
	_, err := Parse(strings.NewReader(body), FormatAuto)
	if err == nil {
		t.Fatal("段数不对时应当报错")
	}
	if strings.Contains(err.Error(), "pw1") {
		t.Fatalf("错误文本里带出了凭据: %s", err.Error())
	}
}

func TestParse空清单报错(t *testing.T) {
	if _, err := Parse(strings.NewReader("\n\n"), FormatAuto); err == nil {
		t.Fatal("空清单应当报错")
	}
}
```

- [ ] **Step 2: 跑测试确认失败**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/importer/... -count=1
```

期望：`FAIL`，报 `no Go files in .../internal/importer` 或 `undefined: Parse`。

- [ ] **Step 3: 写实现**

`internal/importer/parse.go`：

```go
// Package importer 解析账号清单。
//
// ⚠️ **清单是凭据文件** —— 只从路径读,错误文本里不回显行内容。
package importer

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"strings"
)

// FormatAuto 让 Parse 按内容自动判别格式。
const FormatAuto = "auto"

// 分隔符格式的字段分隔符 —— 沿用 gptrgtry 清单的 "----" 习惯。
const sep = "----"

// Entry 是一行账号。
type Entry struct {
	// Email 是账号邮箱(必填)。
	Email string
	// Password 是账号密码。
	Password string
	// TOTPSecret 是 MFA 的 Base32 密钥;账号没开 MFA 时可以为空。
	TOTPSecret string
}

// Parse 读清单并解析。
//
// format 取 FormatAuto ⇒ 按第一行内容自动判别:行首是 "{" ⇒ JSONL,否则分隔符。
//
// ⚠️ **错误文本里只有行号** —— 没有邮箱、没有密码、没有 TOTP 密钥。
func Parse(r io.Reader, format string) ([]Entry, error) {
	if r == nil {
		return nil, errors.New("清单源是空的")
	}
	sc := bufio.NewScanner(r)
	// 一行不到 1MB:够放一个账号,又不至于让恶意行吃光内存。
	sc.Buffer(make([]byte, 0, 64*1024), 1024*1024)

	var out []Entry
	line := 0
	kind := strings.ToLower(strings.TrimSpace(format))
	if kind == "" {
		kind = FormatAuto
	}
	auto := kind == FormatAuto
	for sc.Scan() {
		line++
		text := strings.TrimSpace(sc.Text())
		if text == "" {
			continue
		}
		if auto {
			if strings.HasPrefix(text, "{") {
				kind = "jsonl"
			} else {
				kind = "sep"
			}
			auto = false
		}
		var e Entry
		var err error
		switch kind {
		case "jsonl":
			e, err = parseJSONLine(text)
		case "sep":
			e, err = parseSepLine(text)
		default:
			return nil, fmt.Errorf("清单格式 %q 不认识", kind)
		}
		if err != nil {
			return nil, fmt.Errorf("第 %d 行: %w", line, err)
		}
		out = append(out, e)
	}
	if err := sc.Err(); err != nil {
		return nil, fmt.Errorf("读清单失败(第 %d 行): %w", line+1, err)
	}
	if len(out) == 0 {
		return nil, errors.New("清单里没有账号")
	}
	return out, nil
}

// parseJSONLine 解析一行 JSONL。
//
// ⚠️ **不用 json 的报错文本** —— 它可能带上原始片段。
func parseJSONLine(text string) (Entry, error) {
	var rec struct {
		Email      string `json:"email"`
		Password   string `json:"password"`
		TOTPSecret string `json:"totp_secret"`
	}
	if err := json.Unmarshal([]byte(text), &rec); err != nil {
		return Entry{}, errors.New("不是合法的 JSON")
	}
	e := Entry{
		Email:      strings.TrimSpace(rec.Email),
		Password:   rec.Password,
		TOTPSecret: strings.TrimSpace(rec.TOTPSecret),
	}
	if e.Email == "" {
		return Entry{}, errors.New("缺少邮箱")
	}
	return e, nil
}

// parseSepLine 解析一行 "email----password----totp_secret"。
func parseSepLine(text string) (Entry, error) {
	parts := strings.Split(text, sep)
	if len(parts) != 3 {
		return Entry{}, fmt.Errorf("字段数是 %d, 想要 3(email%spassword%stotp_secret)", len(parts), sep, sep)
	}
	e := Entry{
		Email:      strings.TrimSpace(parts[0]),
		Password:   strings.TrimSpace(parts[1]),
		TOTPSecret: strings.TrimSpace(parts[2]),
	}
	if e.Email == "" {
		return Entry{}, errors.New("缺少邮箱")
	}
	return e, nil
}
```

- [ ] **Step 4: 跑测试 + 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/importer/... -count=1 && go build ./... && go vet ./...
git add internal/importer
git commit -m "feat(importer): 账号清单解析(分隔符 / JSONL)

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 2.2 —— `register.Config` 扩语言 / 时区（让注册域用账号自己的指纹）

**Files:**
- Modify: `internal/register/register.go`（`Config` 加三个字段；`newClient` 透传）
- Modify: `internal/register/register_test.go`（补一条断言）

**Interfaces:**
- Consumes: `internal/auth.Config{Language, Languages, Timezone}`
- Produces: `register.Config{Language, Languages, Timezone string}` —— **零值 ⇒ 行为与从前一字不差**

- [ ] **Step 1: 写失败测试**

在 `internal/register/register_test.go` 里加：

```go
func TestConfig语言与时区透传到auth客户端(t *testing.T) {
	// 用假服务器起一次登录,断言请求头里的 accept-language 与时区相关参数。
	// ⚠️ 具体断言方式沿用本文件既有的假服务器写法,不要另起一套。
	// ...
}
```

⚠️ **实现这一条前先读 `internal/register/register_test.go` 里既有的假服务器测试** —— 沿用它起服务器、断言请求头的手法，不要另发明一套。

- [ ] **Step 2: 跑测试确认失败**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/register/... -count=1
```

- [ ] **Step 3: 改实现**

`internal/register/register.go` 的 `Config` 加：

```go
	// Language / Languages / Timezone 是浏览器画像的语言与时区。
	//
	// ⚠️ **为什么需要** —— auth 客户端的默认值是 zh-CN / Asia/Shanghai,
	// 而账号绑定的指纹模板可能是 en-US / America/New_York
	// ⇒ UA 说英文、Accept-Language 说中文 ⇒ **自相矛盾**。
	//
	// ⚠️ **零值 ⇒ 与从前一字不差** —— auth.Config 会自己填默认值。
	Language  string
	Languages string
	Timezone  string
```

`newClient` 改成：

```go
	client, err := auth.NewClient(auth.Config{
		Proxy:     cfg.Proxy,
		UserAgent: cfg.UserAgent,
		SkipSO:    cfg.SkipSO,
		// ⚠️ 设备 id 必须传下去 —— 不传的话 auth 客户端会自己生成一个,
		// 运营指定的设备 id 就被丢掉了(这正是本卡要修的那件事)。
		DeviceID: cfg.DeviceID,
		// ⚠️ 语言与时区也要传下去 —— 否则 auth 客户端永远用默认的
		// zh-CN / Asia/Shanghai,与账号绑定的指纹模板对不上。
		Language:  cfg.Language,
		Languages: cfg.Languages,
		Timezone:  cfg.Timezone,
	})
```

- [ ] **Step 4: 跑测试 + 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/register/... -count=1 && go build ./... && go vet ./...
git add internal/register
git commit -m "feat(register): Config 透传语言与时区,让注册域用账号自己的指纹

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 2.3 —— `gptimg2 login`：清单 + 密码 + TOTP ⇒ 登录 ⇒ 落库

**Files:**
- Create: `internal/onboard/onboard.go`（登录 + 落库的编排）
- Create: `internal/onboard/onboard_test.go`
- Modify: `cmd/gptimg2/main.go`（加 `login` 子命令 + 开关）
- Modify: `cmd/gptimg2/main_test.go`

**Interfaces:**
- Consumes: `internal/importer.Parse`、`internal/register.Login`、`internal/browserfp`、`internal/proxy`、`internal/pool.Importer`
- Produces:
  ```go
  package onboard

  // Options 是入场的可调项。
  type Options struct {
      Now func() time.Time
      Logger *log.Logger
      // Proxy 是代理分配器;nil ⇒ 不分配(记录里必须自带 proxy_url)。
      Proxy pool.ProxyAllocator
      // Templates 是指纹模板候选;nil ⇒ browserfp.Templates()。
      Templates []browserfp.Template
      // Concurrency 是并发登录数;<=0 ⇒ 2。
      Concurrency int
      // UUID 生成 device_id;nil ⇒ util.NewUUID。
      UUID func() string
  }

  // Result 是一次入场的统计。
  type Result struct {
      Total    int
      Imported int
      Skipped  int
      Failed   int
  }

  // Run 读清单、逐个登录、落库。
  //
  // ⚠️ **一行失败不影响整批**。
  func Run(ctx context.Context, entries []importer.Entry, opts Options) (Result, error)
  ```

- [ ] **Step 1: 写失败测试**

`internal/onboard/onboard_test.go`（**全部离线** —— 用 `httptest` 起假 auth 服务）：

```go
package onboard

import (
	"context"
	"strings"
	"testing"

	"gptimg2/internal/browserfp"
	"gptimg2/internal/importer"
	"gptimg2/internal/pool"
	poolsqlite "gptimg2/internal/pool/sqlite"
)

func TestRun登录成功落库(t *testing.T) {
	// ⚠️ 假 auth 服务要覆盖 authorize / session_dump / continue /
	// password verify / token exchange 五步;沿用 internal/register 的既有测试手法。
	srv := startFakeAuth(t)
	defer srv.Close()

	store, err := poolsqlite.Open(":memory:")
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	entries := []importer.Entry{{Email: "a@example.com", Password: "pw", TOTPSecret: "TOTPA"}}
	res, err := Run(context.Background(), entries, Options{
		AuthBaseURL: srv.URL,
		Store:       store,
		Templates:   browserfp.Templates(),
	})
	if err != nil {
		t.Fatalf("Run: %v", err)
	}
	if res.Imported != 1 {
		t.Fatalf("导入数 = %d, 想要 1", res.Imported)
	}
	accs, err := store.ListAccounts(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if len(accs) != 1 {
		t.Fatalf("库里条数 = %d", len(accs))
	}
	if accs[0].AccessToken == "" || accs[0].RefreshToken == "" {
		t.Fatal("token 没落库")
	}
	// ⚠️ 错误文本不许带凭据
	if strings.Contains(res.FailedReason, "pw") {
		t.Fatalf("失败原因里带了凭据: %s", res.FailedReason)
	}
}
```

⚠️ `Options` 在上面的示例里多了 `AuthBaseURL` 与 `Store` 两个字段 —— **以实现为准**，最终定义如下：

```go
type Options struct {
	Now func() time.Time
	Logger *log.Logger
	// Store 是账号库;nil ⇒ 报错。
	Store pool.Store
	// AuthBaseURL 覆盖 auth 域根;留空用 auth.Base;测试指向 httptest 假服务器。
	AuthBaseURL string
	// Proxy 是代理分配器;nil ⇒ 不分配。
	Proxy pool.ProxyAllocator
	// Templates 是指纹模板候选;nil ⇒ browserfp.Templates()。
	Templates []browserfp.Template
	// Concurrency 是并发登录数;<=0 ⇒ 2。
	Concurrency int
	// UUID 生成 device_id;nil ⇒ util.NewUUID。
	UUID func() string
}
```

`Result` 里**没有** `FailedReason`（那会带凭据）—— 改成：

```go
type Result struct {
	Total    int
	Imported int
	Skipped  int
	Failed   int
	// Failures 是失败明细;**只有行号与短原因**,没有邮箱/密码/token。
	Failures []Failure
}

type Failure struct {
	Index  int    // 清单里的第几行(从 1 开始)
	Reason string // 短标签,如 "login_failed"
}
```

- [ ] **Step 2: 跑测试确认失败**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/onboard/... -count=1
```

- [ ] **Step 3: 写实现**

`internal/onboard/onboard.go`（骨架）：

```go
// Package onboard 把账号清单变成库里的账号。
//
// ⚠️ **一行失败不影响整批** —— 失败只记行号与短原因。
package onboard

import (
	"context"
	"errors"
	"fmt"
	"log"
	"strings"
	"sync"
	"time"

	"gptimg2/internal/browserfp"
	"gptimg2/internal/importer"
	"gptimg2/internal/pool"
	"gptimg2/internal/register"
	"gptimg2/internal/util"
)

// Options 是入场的可调项。
type Options struct {
	Now    func() time.Time
	Logger *log.Logger
	Store  pool.Store
	// AuthBaseURL 覆盖 auth 域根;留空用 auth.Base。
	AuthBaseURL string
	// Proxy 是代理分配器;nil ⇒ 不分配。
	Proxy pool.ProxyAllocator
	// Templates 是指纹模板候选;nil ⇒ browserfp.Templates()。
	Templates []browserfp.Template
	// Concurrency 是并发登录数;<=0 ⇒ 2。
	Concurrency int
	// UUID 生成 device_id;nil ⇒ util.NewUUID。
	UUID func() string
}

// Failure 是一次失败。
type Failure struct {
	Index  int
	Reason string
}

// Result 是一次入场的统计。
type Result struct {
	Total    int
	Imported int
	Skipped  int
	Failed   int
	Failures []Failure
}

// Run 读清单、逐个登录、落库。
func Run(ctx context.Context, entries []importer.Entry, opts Options) (Result, error) {
	if opts.Store == nil {
		return Result{}, errors.New("入场没有存储层")
	}
	now := opts.Now
	if now == nil {
		now = time.Now
	}
	templates := opts.Templates
	if len(templates) == 0 {
		templates = browserfp.Templates()
	}
	if len(templates) == 0 {
		return Result{}, errors.New("指纹模板库是空的")
	}
	concurrency := opts.Concurrency
	if concurrency <= 0 {
		concurrency = 2
	}
	uuid := opts.UUID
	if uuid == nil {
		uuid = util.NewUUID
	}

	var (
		mu       sync.Mutex
		res      = Result{Total: len(entries)}
		sem      = make(chan struct{}, concurrency)
		wg       sync.WaitGroup
		imported = map[string]bool{}
	)

	for i, e := range entries {
		// ⚠️ 同一个邮箱不重复登录 —— 二次登录会吊销前一次 session 的 token。
		if _, err := opts.Store.GetAccountByEmail(ctx, e.Email); err == nil {
			mu.Lock()
			res.Skipped++
			mu.Unlock()
			continue
		}
		wg.Add(1)
		go func(idx int, ent importer.Entry) {
			defer wg.Done()
			sem <- struct{}{}
			defer func() { <-sem }()

			rec, reason, err := loginOne(ctx, ent, templates[idx%len(templates)], opts, uuid)
			if err != nil {
				mu.Lock()
				res.Failed++
				res.Failures = append(res.Failures, Failure{Index: idx + 1, Reason: reason})
				mu.Unlock()
				return
			}
			mu.Lock()
			defer mu.Unlock()
			if imported[rec.Email] {
				res.Skipped++
				return
			}
			imported[rec.Email] = true
			res.Imported++
		}(i, e)
	}
	wg.Wait()
	return res, nil
}
```

⚠️ **落库这一步用 `pool.Importer`**（一个事务写一批），不要自己写 SQL：

```go
	imp := pool.NewImporter(opts.Store, opts.Proxy, pool.ImportOptions{UUID: uuid})
	if _, err := imp.Import(ctx, strings.NewReader(jsonlOf(recs))); err != nil { ... }
```

⇒ 为了能复用 `pool.Importer`，`loginOne` 先把每个账号的凭据收集成 `pool.ImportRecord`，全部登录完再一次性 `Import`（**一个事务**）。
⚠️ 这意味着**登录全部完成才落库** —— 中途崩溃 ⇒ 已登录的号白登了（但 token 没丢，可以从日志里捞）。**可接受**：v1 的清单规模是几十到几百个号。
⚠️ 若要「登录一个落一个」，就把 `pool.Importer` 换成逐条 `InsertAccount` —— **但那样就没有事务原子性**。⇒ v1 选「全批一个事务」，并在 README 里写明。

`loginOne` 的实现要点：

```go
func loginOne(ctx context.Context, ent importer.Entry, tpl browserfp.Template, opts Options, uuid func() string) (pool.ImportRecord, string, error) {
	// ① 分配代理(粘性 ⇒ 同号永远同出口)
	proxyURL, proxyIdentity := "", ""
	if opts.Proxy != nil {
		var err error
		proxyURL, proxyIdentity, err = opts.Proxy.Allocate(ctx, ent.Email)
		if err != nil {
			return pool.ImportRecord{}, "proxy_unavailable", err
		}
	}
	// ② 每号唯一的 device_id
	deviceID := uuid()
	if deviceID == "" {
		return pool.ImportRecord{}, "device_id_failed", errors.New("生成设备 id 失败")
	}
	// ③ 登录(密码 + TOTP 都在 register.Login 里面)
	st, err := register.Login(register.Config{
		Email:      ent.Email,
		Password:   ent.Password,
		TOTPSecret: ent.TOTPSecret,
		Proxy:      proxyURL,
		// ⚠️ **注册域必须用账号绑定的模板** —— 与生图域同一套 UA/语言/时区。
		UserAgent: tpl.UA,
		Language:  tpl.Profile.Language,
		Timezone:  tpl.Timezone,
		DeviceID:  deviceID,
		BaseURL:   opts.AuthBaseURL,
	})
	if err != nil {
		if errors.Is(err, register.ErrPasswordlessLogin) {
			return pool.ImportRecord{}, "passwordless_login", err
		}
		return pool.ImportRecord{}, "login_failed", err
	}
	toks := st.Tokens()
	if toks == nil || toks.AccessToken == "" || toks.RefreshToken == "" {
		return pool.ImportRecord{}, "no_token", errors.New("登录没拿到 token")
	}
	// ⚠️ **device_id 用 State 里那个** —— 客户端自己生成时会覆盖 cfg 里的。
	return pool.ImportRecord{
		Email:         ent.Email,
		AccessToken:   toks.AccessToken,
		RefreshToken:  toks.RefreshToken,
		DeviceID:      st.DeviceID(),
		FingerprintID: tpl.ID,
		ProxyURL:      proxyURL,
		ProxyIdentity: proxyIdentity,
	}, "", nil
}
```

⚠️ **`st.DeviceID()` 不是 `cfg.DeviceID`** —— `auth.NewClient` 在 cfg 为空时会自己生成一个。

- [ ] **Step 4: 加 `login` 子命令**

`cmd/gptimg2/main.go`：

- `command` 结构加 `cmdLogin = "login"`。
- `run` 的 switch 加 `case cmdLogin: return runLogin(ctx, cmd, stdout, stderr)`。
- 开关：
  ```go
  fs.StringVar(&o.loginFile, "file", "", "账号清单文件(分隔符或 JSONL)")
  fs.IntVar(&o.loginConcurrency, "concurrency", 0, "并发登录数;0 = 用配置里的值")
  ```
  ⚠️ `-file` 这个 flag **已经存在**（`import` 用的）⇒ **复用它**，不新增。
- `runLogin` 的流程：
  1. 读配置（`internal/config.Load`）⇒ 拿 `accounts.list` / `accounts.format` / `pool.import_concurrency`。
  2. `os.Open(o.loginFile)` ⇒ `importer.Parse(f, format)`。
  3. 装配代理来源（Task 1.1 的 `OrderedSource`）⇒ `pool.ProxyAllocator`。
  4. `onboard.Run(ctx, entries, opts)`。
  5. 打印统计（**只打数字与短原因，不打邮箱**）。

- [ ] **Step 5: 跑测试 + 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/onboard/... ./cmd/... -count=1 && go build ./... && go vet ./...
git add internal/onboard cmd/gptimg2
git commit -m "feat(onboard): 清单 + 密码 + TOTP 登录入场并落库

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 3.1 —— `internal/queue`：通用队列库

**Files:**
- Create: `internal/queue/queue.go`
- Create: `internal/queue/queue_test.go`

**Interfaces:**
- Consumes: 无
- Produces:
  ```go
  package queue

  var ErrClosed = errors.New("队列已关闭")

  type Queue[T any] struct{ ... }

  func New[T any](cap int) *Queue[T]          // cap<=0 = 无界
  func (q *Queue[T]) Push(item T) bool        // 有界且满 ⇒ false
  func (q *Queue[T]) Pop() (T, bool)          // 非阻塞
  func (q *Queue[T]) PopWait(ctx) (T, error)  // 阻塞:等元素 / ctx 取消 / 关闭
  func (q *Queue[T]) PopIf(ctx, pred func(T) bool) (T, error)
  func (q *Queue[T]) RemoveFirst(pred func(T) bool) bool
  func (q *Queue[T]) Snapshot() []T            // 当前内容的副本(只读)
  func (q *Queue[T]) Len() int
  func (q *Queue[T]) Close() error
  ```

- [ ] **Step 1: 写失败测试**

`internal/queue/queue_test.go`：

```go
package queue

import (
	"context"
	"errors"
	"sync"
	"testing"
	"time"
)

func TestPushPopFIFO(t *testing.T) {
	q := New[int](0)
	for i := 0; i < 3; i++ {
		q.Push(i)
	}
	for i := 0; i < 3; i++ {
		v, ok := q.Pop()
		if !ok || v != i {
			t.Fatalf("Pop = %v,%v 想要 %d", v, ok, i)
		}
	}
}

func Test有界满了拒绝(t *testing.T) {
	q := New[int](2)
	if !q.Push(1) || !q.Push(2) {
		t.Fatal("前两个应当成功")
	}
	if q.Push(3) {
		t.Fatal("满了应当拒绝")
	}
}

func TestPopWait被关闭唤醒(t *testing.T) {
	q := New[int](0)
	done := make(chan error, 1)
	go func() {
		_, err := q.PopWait(context.Background())
		done <- err
	}()
	time.Sleep(20 * time.Millisecond)
	q.Close()
	select {
	case err := <-done:
		if !errors.Is(err, ErrClosed) {
			t.Fatalf("err = %v, 想要 ErrClosed", err)
		}
	case <-time.After(time.Second):
		t.Fatal("关闭没有唤醒等待者")
	}
}

func TestPopWait被ctx取消唤醒(t *testing.T) {
	q := New[int](0)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() {
		_, err := q.PopWait(ctx)
		done <- err
	}()
	time.Sleep(20 * time.Millisecond)
	cancel()
	select {
	case err := <-done:
		if !errors.Is(err, context.Canceled) {
			t.Fatalf("err = %v, 想要 context.Canceled", err)
		}
	case <-time.After(time.Second):
		t.Fatal("取消没有唤醒等待者")
	}
}

func TestRemoveFirst按谓词摘除(t *testing.T) {
	q := New[int](0)
	q.Push(1)
	q.Push(2)
	q.Push(3)
	if !q.RemoveFirst(func(v int) bool { return v == 2 }) {
		t.Fatal("应当摘掉 2")
	}
	if q.Len() != 2 {
		t.Fatalf("长度 = %d, 想要 2", q.Len())
	}
	if v, _ := q.Pop(); v != 1 {
		t.Fatalf("队头 = %d, 想要 1", v)
	}
}

func Test并发PushPop不竞态(t *testing.T) {
	q := New[int](0)
	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func(n int) {
			defer wg.Done()
			for j := 0; j < 100; j++ {
				q.Push(n*100 + j)
			}
		}(i)
	}
	wg.Add(1)
	go func() {
		defer wg.Done()
		for i := 0; i < 400; i++ {
			q.Pop()
		}
	}()
	wg.Wait()
}
```

⚠️ `time.Sleep` 在这里只用于「让等待者先睡下」—— 这是**同步**而非「等业务结果」，可接受；不要用它测超时逻辑。

- [ ] **Step 2: 跑测试确认失败**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/queue/... -count=1
```

- [ ] **Step 3: 写实现**

`internal/queue/queue.go`：

```go
// Package queue 是一个通用的 FIFO 队列。
//
// ⚠️ **为什么用 mutex + sync.Cond 而不是 channel** ——
// 有界 + 谓词取 + 关闭唤醒三件事用 channel 很难写干净。
package queue

import (
	"context"
	"errors"
	"sync"
)

// ErrClosed 是队列关闭后等待者拿到的错误。
var ErrClosed = errors.New("队列已关闭")

// Queue 是一个 FIFO 队列。
//
// ⚠️ **泛型** —— 不绑账号;账号池、代理池、任务队列都能用。
type Queue[T any] struct {
	mu     sync.Mutex
	cond   *sync.Cond
	items  []T
	closed bool
	cap    int
}

// New 造一个队列。cap <= 0 ⇒ 无界。
func New[T any](cap int) *Queue[T] {
	q := &Queue[T]{cap: cap}
	q.cond = sync.NewCond(&q.mu)
	return q
}

// Push 追加一个元素。
//
// ⚠️ **有界且满 ⇒ 返回 false** —— 调用方要自己决定丢弃还是阻塞。
// ⚠️ **关闭后返回 false** —— 不接受新元素。
func (q *Queue[T]) Push(item T) bool {
	q.mu.Lock()
	defer q.mu.Unlock()
	if q.closed {
		return false
	}
	if q.cap > 0 && len(q.items) >= q.cap {
		return false
	}
	q.items = append(q.items, item)
	q.cond.Signal()
	return true
}

// Pop 非阻塞取一个元素。
func (q *Queue[T]) Pop() (T, bool) {
	q.mu.Lock()
	defer q.mu.Unlock()
	if len(q.items) == 0 {
		var zero T
		return zero, false
	}
	v := q.items[0]
	q.items = q.items[1:]
	return v, true
}

// PopWait 阻塞取一个元素。
//
// ⚠️ **ctx 取消与关闭都要唤醒等待者** —— 否则停机时会有一堆请求永久挂着。
func (q *Queue[T]) PopWait(ctx context.Context) (T, error) {
	var zero T
	if err := ctx.Err(); err != nil {
		return zero, err
	}
	// ⚠️ **每次等待起一个「ctx 唤醒」的小 goroutine** ——
	// 它只活到这次调用结束(靠 stop 关闭),不会泄漏。
	stop := make(chan struct{})
	defer close(stop)
	go func() {
		select {
		case <-ctx.Done():
			q.cond.Broadcast()
		case <-stop:
		}
	}()

	q.mu.Lock()
	defer q.mu.Unlock()
	for {
		if q.closed {
			return zero, ErrClosed
		}
		if len(q.items) > 0 {
			v := q.items[0]
			q.items = q.items[1:]
			return v, nil
		}
		q.cond.Wait()
	}
}

// PopIf 取第一个满足 pred 的元素。
//
// ⚠️ **不满足的元素留在原位** —— 队列顺序不被打乱。
func (q *Queue[T]) PopIf(ctx context.Context, pred func(T) bool) (T, error) {
	var zero T
	if err := ctx.Err(); err != nil {
		return zero, err
	}
	stop := make(chan struct{})
	defer close(stop)
	go func() {
		select {
		case <-ctx.Done():
			q.cond.Broadcast()
		case <-stop:
		}
	}()

	q.mu.Lock()
	defer q.mu.Unlock()
	for {
		if q.closed {
			return zero, ErrClosed
		}
		for i, v := range q.items {
			if pred(v) {
				out := q.items[i]
				q.items = append(q.items[:i], q.items[i+1:]...)
				return out, nil
			}
		}
		q.cond.Wait()
	}
}

// RemoveFirst 摘掉第一个满足 pred 的元素。
func (q *Queue[T]) RemoveFirst(pred func(T) bool) bool {
	q.mu.Lock()
	defer q.mu.Unlock()
	for i, v := range q.items {
		if pred(v) {
			q.items = append(q.items[:i], q.items[i+1:]...)
			return true
		}
	}
	return false
}

// Snapshot 返回当前内容的副本。
//
// ⚠️ **给「孤儿比对」用** —— 巡查要拿队列里的 id 集合与 DB 对账。
func (q *Queue[T]) Snapshot() []T {
	q.mu.Lock()
	defer q.mu.Unlock()
	out := make([]T, len(q.items))
	copy(out, q.items)
	return out
}

// Len 是当前元素个数。
func (q *Queue[T]) Len() int {
	q.mu.Lock()
	defer q.mu.Unlock()
	return len(q.items)
}

// Close 关闭队列并唤醒全部等待者。
func (q *Queue[T]) Close() error {
	q.mu.Lock()
	defer q.mu.Unlock()
	if q.closed {
		return nil
	}
	q.closed = true
	q.cond.Broadcast()
	return nil
}
```

- [ ] **Step 4: 跑测试 + 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/queue/... -count=1 -race && go build ./... && go vet ./...
git add internal/queue
git commit -m "feat(queue): 通用 FIFO 队列库(有界 / 谓词取 / 关闭唤醒)

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---
### Task 3.2 —— `internal/pool`：加 token 过期时刻

**Files:**
- Modify: `internal/pool/store.go`（`Account` 加 3 个字段；`Store` 加 `SetTokenExpiry`）
- Modify: `internal/pool/sqlite/schema.sql`（加 3 列）
- Modify: `internal/pool/sqlite/sqlite.go`（加 3 列到 `accountColumns` 与各 SELECT；实现 `SetTokenExpiry`）
- Modify: `internal/pool/postgres/schema.sql` + `internal/pool/postgres/*.go`（同上）
- Modify: `internal/pool/refresh.go`（`RefreshOutcome` 加 2 个字段）
- Modify: `internal/pool/authrefresh/authrefresh.go`（填过期时刻）
- Modify: `internal/pool/pooltest/*.go`（补 `SetTokenExpiry` 的契约用例）
- Modify: `internal/pool/store_test.go` / `internal/pool/refresh_test.go`（补断言）

**Interfaces:**
- Consumes: `auth.TokenResponse.ExpiresIn`、`auth.RefreshResponse.EarliestRefreshAt`
- Produces:
  ```go
  // pool.Account 新增字段
  AccessTokenExpiresAt         time.Time
  RefreshTokenEarliestRefreshAt time.Time
  RefreshTokenExpiresAt       time.Time

  // pool.Store 新增方法(两套实现都要有)
  SetTokenExpiry(ctx context.Context, id int64, accessExpiresAt, refreshEarliestRefreshAt, refreshExpiresAt time.Time) error

  // pool.RefreshOutcome 新增字段
  AccessExpiresAt         time.Time
  RefreshEarliestRefreshAt time.Time
  ```

- [ ] **Step 1: 写失败测试**

`internal/pool/pooltest/` 里补一条契约用例（**sqlite 与 postgres 共用**）：

```go
// runTokenExpiryCases 是「token 过期时刻」的契约用例。
//
// ⚠️ **两套实现都要过** —— 所以它必须写在 pooltest 里,不能写在 sqlite 的测试里。
func runTokenExpiryCases(t *testing.T, open func(t *testing.T) (pool.Store, Clock)) {
	t.Run("T54.1 SetTokenExpiry写入三个时刻", func(t *testing.T) {
		st, _ := open(t)
		defer st.Close()
		ctx := context.Background()
		id, err := st.InsertAccount(ctx, pool.Account{
			Email: "exp@example.com", Status: pool.StatusFresh,
			FingerprintID: 1, DeviceID: "dev-exp",
		})
		if err != nil {
			t.Fatal(err)
		}
		at := time.Unix(1700000000, 0).UTC()
		rt := time.Unix(1700086400, 0).UTC()
		xt := time.Unix(1700788800, 0).UTC()
		if err := st.SetTokenExpiry(ctx, id, at, rt, xt); err != nil {
			t.Fatalf("SetTokenExpiry: %v", err)
		}
		acc, err := st.GetAccount(ctx, id)
		if err != nil {
			t.Fatal(err)
		}
		if !acc.AccessTokenExpiresAt.Equal(at) {
			t.Fatalf("access 过期时刻 = %v, 想要 %v", acc.AccessTokenExpiresAt, at)
		}
		if !acc.RefreshTokenEarliestRefreshAt.Equal(rt) {
			t.Fatalf("refresh 最早刷新时刻 = %v, 想要 %v", acc.RefreshTokenEarliestRefreshAt, rt)
		}
		if !acc.RefreshTokenExpiresAt.Equal(xt) {
			t.Fatalf("refresh 过期时刻 = %v, 想要 %v", acc.RefreshTokenExpiresAt, xt)
		}
	})
}
```

并把 `runTokenExpiryCases` 挂进 `RunStoreSuite`（在 `pooltest` 的主套件函数里调用）。

- [ ] **Step 2: 跑测试确认失败**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/pool/... -count=1
```

期望：编译失败（`SetTokenExpiry` 未定义）—— ⚠️ **这是「编译失败」而不是「断言失败」**。
⇒ 按 Global Constraints 的「变异必须让断言失败变红」那条：**这一步允许编译失败**（接口还没加），但**加完接口、实现还没写时必须变成断言失败**。⇒ Step 3 分两步：先加接口（编译红），再写实现（断言绿）。

- [ ] **Step 3: 加 `Account` 字段与 `Store` 方法声明**

`internal/pool/store.go` 的 `Account` 加：

```go
	// AccessTokenExpiresAt 是 access token 的过期时刻。
	//
	// ⚠️ **不能靠解 JWT 算** —— access_token 的 claim 里没有 exp
	// (抓包记录),只能靠签发时刻 + expires_in 推。
	AccessTokenExpiresAt time.Time
	// RefreshTokenEarliestRefreshAt 是 refresh token「最早能刷新的时刻」
	// (上游给的 earliest_refresh_at,实测 = 服务端 now + 9 天)。
	RefreshTokenEarliestRefreshAt time.Time
	// RefreshTokenExpiresAt 是 refresh token 的过期时刻(保守估算)。
	RefreshTokenExpiresAt time.Time
```

`Store` 接口加：

```go
	// SetTokenExpiry 写 token 的三个过期时刻。
	//
	// ⚠️ **为什么单开一个方法而不是改 SetTokens 的签名** ——
	// SetTokens 是窄写且被既有代码大量调用;改签名要动接口 + 两套实现 +
	// 所有调用点 + 契约套件。加方法只动接口 + 两套实现。
	//
	// ⚠️ **零值表示「不知道」** —— 不写这一列就是零值,
	// 准入检查要把它当「未知」而不是「已过期」。
	SetTokenExpiry(ctx context.Context, id int64, accessExpiresAt, refreshEarliestRefreshAt, refreshExpiresAt time.Time) error
```

- [ ] **Step 4: 改 schema 与两套实现**

`internal/pool/sqlite/schema.sql` 在 `accounts` 表里加三列（放在 `refresh_token` 后面）：

```sql
  access_token_expires_at         INTEGER,
  refresh_token_earliest_refresh_at INTEGER,
  refresh_token_expires_at        INTEGER,
```

⚠️ **时间列一律 INTEGER（Unix 秒）** —— 既有列（`status_until` / `image_reset_at`）都是这样，读写时用 `util` 的时间归一（UTC 整秒）。

`internal/pool/sqlite/sqlite.go`：
- `accountColumns` 常量加三个列名（顺序与 schema 一致，**两处必须一致**）；
- 所有 `SELECT accountColumns` 的地方自动带上了（不改）；
- `INSERT` 的参数列表加三个值；
- `scanAccount` 的扫描顺序加三个 `sql.NullInt64` → `time.Time`；
- 实现 `SetTokenExpiry`：

```go
// SetTokenExpiry 写 token 的三个过期时刻。
//
// ⚠️ **零值不写** —— 传零值表示「不知道」,写进去会把「未知」变成「1970 年已过期」。
func (s *Store) SetTokenExpiry(ctx context.Context, id int64, accessExpiresAt, refreshEarliestRefreshAt, refreshExpiresAt time.Time) error {
	_, err := s.q.ExecContext(ctx,
		`UPDATE accounts SET access_token_expires_at = ?, refresh_token_earliest_refresh_at = ?,
		 refresh_token_expires_at = ?, updated_at = ? WHERE id = ?`,
		nullableUnix(accessExpiresAt), nullableUnix(refreshEarliestRefreshAt), nullableUnix(refreshExpiresAt),
		s.now().UTC().Unix(), id)
	return err
}
```

⚠️ **`nullableUnix(t)` 零值返回 `nil`** —— 这样写进库就是 NULL ⇒ 读出来是零值 ⇒ 「未知」。
⚠️ sqlite 与 postgres **两套实现的 SQL 只差占位符**（`?` vs `$1..$n`）——照抄既有方法的写法。

- [ ] **Step 5: 改 `RefreshOutcome` 与 `authrefresh`**

`internal/pool/refresh.go`：

```go
type RefreshOutcome struct {
	AccessToken  string
	RefreshToken string
	// AccessExpiresAt 是新的 access token 的过期时刻。
	//
	// ⚠️ **零值表示「上游没给 expires_in」** —— 调用方按「未知」处理。
	AccessExpiresAt time.Time
	// RefreshEarliestRefreshAt 是新的 refresh token 最早能刷新的时刻。
	RefreshEarliestRefreshAt time.Time
	// RefreshExpiresAt 是新的 refresh token 的过期时刻(保守估算)。
	//
	// ⚠️ **零值表示「不知道」** —— 调用方按「未知」处理,不要当成已过期。
	RefreshExpiresAt time.Time
	Dead             bool
	Reason           string
}
```

`internal/pool/authrefresh/authrefresh.go` 的 `RefreshTokens`：

```go
	// ⚠️ **过期时刻必须带出来** —— 上游给了 expires_in(实测 864000 秒 = 10 天)
	// 与 earliest_refresh_at(服务端 now + 9 天),丢了就只能靠 401 被动发现。
	out := pool.RefreshOutcome{
		AccessToken:  resp.AccessToken,
		RefreshToken: resp.RefreshToken,
	}
	if resp.ExpiresIn > 0 {
		out.AccessExpiresAt = r.now().Add(time.Duration(resp.ExpiresIn) * time.Second)
	}
	if resp.EarliestRefreshAt > 0 {
		out.RefreshEarliestRefreshAt = time.Unix(resp.EarliestRefreshAt, 0).UTC()
	}
```

⚠️ `authrefresh.Refresher` **现在没有时钟字段** ⇒ 要加一个 `Now func() time.Time`（零值 ⇒ `time.Now`），并让 `NewRefresher()` 保持原签名（零值兜底）。

- [ ] **Step 6: 跑测试**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/pool/... -count=1 && go build ./... && go vet ./...
```

⚠️ `internal/pool/postgres` 的测试在没有 Postgres 时会 skip —— **skip 是允许的**，但**编译必须过**。

- [ ] **Step 7: 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
git add internal/pool
git commit -m "feat(pool): 加 token 的三个过期时刻(列 / 字段 / SetTokenExpiry / RefreshOutcome)

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 3.3 —— `internal/pool`：加选号查询（热池要用的三条）

**Files:**
- Modify: `internal/pool/store.go`（`Store` 加三个方法）
- Modify: `internal/pool/sqlite/sqlite.go`（实现）
- Modify: `internal/pool/postgres/postgres.go`（实现）
- Modify: `internal/pool/pooltest/*.go`（契约用例）

**Interfaces:**
- Consumes: Task 3.2 的 `Account` 新字段
- Produces:
  ```go
  // Store 新增方法
  //
  // ListLoadable 列出「可以进热池」的账号。
  ListLoadable(ctx context.Context, limit int, now time.Time) ([]Account, error)
  //
  // ListInUse 列出 DB 里处于 in_use 的账号(巡查清孤儿用)。
  //
  // ⚠️ **limit <= 0 ⇒ 不限条数** —— 启动复位要一次拿全。
  ListInUse(ctx context.Context, limit int) ([]Account, error)
  //
  // ListExpiringTokens 列出「token 快过期」的账号(巡查找待续期用)。
  ListExpiringTokens(ctx context.Context, before time.Time, limit int) ([]Account, error)
  ```

- [ ] **Step 1: 写失败测试**

`internal/pool/pooltest/` 里加：

```go
func runLoadableCases(t *testing.T, open func(t *testing.T) (pool.Store, Clock)) {
	t.Run("T55.1 ListLoadable只给fresh且按used_count升序", func(t *testing.T) {
		st, _ := open(t)
		defer st.Close()
		ctx := context.Background()
		mk := func(email, device string, used int, status pool.Status) int64 {
			id, err := st.InsertAccount(ctx, pool.Account{
				Email: email, Status: status, FingerprintID: 1, DeviceID: device, UsedCount: used,
			})
			if err != nil {
				t.Fatal(err)
			}
			return id
		}
		mk("a@example.com", "dev-a", 5, pool.StatusFresh)
		mk("b@example.com", "dev-b", 1, pool.StatusFresh)
		mk("c@example.com", "dev-c", 0, pool.StatusCooldown)
		accs, err := st.ListLoadable(ctx, 10, time.Now())
		if err != nil {
			t.Fatal(err)
		}
		if len(accs) != 2 {
			t.Fatalf("条数 = %d, 想要 2", len(accs))
		}
		if accs[0].Email != "b@example.com" {
			t.Fatalf("第一条 = %s, 想要 used_count 最小的 b", accs[0].Email)
		}
	})

	t.Run("T55.2 ListLoadable跳过明确过期的token", func(t *testing.T) {
		st, _ := open(t)
		defer st.Close()
		ctx := context.Background()
		id, err := st.InsertAccount(ctx, pool.Account{
			Email: "exp@example.com", Status: pool.StatusFresh, FingerprintID: 1, DeviceID: "dev-exp",
		})
		if err != nil {
			t.Fatal(err)
		}
		past := time.Now().Add(-time.Hour)
		if err := st.SetTokenExpiry(ctx, id, past, past, past); err != nil {
			t.Fatal(err)
		}
		accs, err := st.ListLoadable(ctx, 10, time.Now())
		if err != nil {
			t.Fatal(err)
		}
		if len(accs) != 0 {
			t.Fatalf("条数 = %d, 想要 0", len(accs))
		}
	})

	t.Run("T55.3 ListLoadable把过期时刻未知的号放行", func(t *testing.T) {
		// ⚠️ 零值 = 不知道 ⇒ 不能当已过期 ⇒ 放行(401 会兜底)。
		st, _ := open(t)
		defer st.Close()
		ctx := context.Background()
		if _, err := st.InsertAccount(ctx, pool.Account{
			Email: "unk@example.com", Status: pool.StatusFresh, FingerprintID: 1, DeviceID: "dev-unk",
		}); err != nil {
			t.Fatal(err)
		}
		accs, err := st.ListLoadable(ctx, 10, time.Now())
		if err != nil {
			t.Fatal(err)
		}
		if len(accs) != 1 {
			t.Fatalf("条数 = %d, 想要 1", len(accs))
		}
	})

	t.Run("T55.4 ListInUse只给in_use", func(t *testing.T) { /* 断言同上 */ })
	t.Run("T55.5 ListExpiringTokens按时刻阈值筛", func(t *testing.T) { /* 断言同上 */ })
}
```

- [ ] **Step 2: 加接口声明 + 实现**

`internal/pool/store.go` 加三个方法签名（带注释说明语义），sqlite / postgres 各实现一次。

sqlite 的 `ListLoadable`：

```sql
SELECT <accountColumns> FROM accounts
WHERE status = ?
  AND (access_token_expires_at IS NULL OR access_token_expires_at > ?)
ORDER BY used_count ASC, id ASC
[ LIMIT ? ]
```

⚠️ **「过期时刻未知」放行**（`IS NULL OR > ?`）—— 与 T55.3 一致。
⚠️ `used_count ASC, id ASC` —— 稳定排序，避免每次查询顺序抖动。

`ListInUse`：

```sql
SELECT <accountColumns> FROM accounts WHERE status = ? ORDER BY id ASC [ LIMIT ? ]
```

`ListExpiringTokens`：

```sql
SELECT <accountColumns> FROM accounts
WHERE access_token_expires_at IS NOT NULL
  AND access_token_expires_at <= ?
  AND status NOT IN (?,?,?,?)
ORDER BY access_token_expires_at ASC, id ASC
[ LIMIT ? ]
```

⚠️ 排除的四个状态：`banned` / `dead` / `disabled` / `need_refresh`（`need_refresh` 已经有人在管了）。

- [ ] **Step 3: 跑测试 + 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/pool/... -count=1 && go build ./... && go vet ./...
git add internal/pool
git commit -m "feat(pool): 加选号查询 ListLoadable / ListInUse / ListExpiringTokens

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 3.4 —— `internal/hotpool`：内存热池核心（快照 + 补货器 + Acquire/Release）

**Files:**
- Create: `internal/hotpool/hotpool.go`
- Create: `internal/hotpool/refill.go`
- Create: `internal/hotpool/hotpool_test.go`
- Create: `internal/hotpool/refill_test.go`
- Create: `internal/pool/stats.go`（`PoolStats`，网关与热池共用，避免 import 环）

**Interfaces:**
- Consumes: `internal/queue`、`internal/pool`（Task 3.2 / 3.3 的新方法）
- Produces:
  ```go
  package hotpool

  type Options struct { /* 见 Step 3 */ }

  type Pool struct { /* ... */ }

  func New(store pool.Store, opts Options) *Pool

  // 实现 gateway.AccountPool:
  func (p *Pool) Acquire(ctx context.Context, candidates []int64) (pool.Lease, error)
  func (p *Pool) Release(ctx context.Context, lease pool.Lease, trigger pool.Trigger, params pool.Params) (pool.Transition, error)

  // 控制台用:
  func (p *Pool) Stats() pool.PoolStats
  func (p *Pool) Remove(id int64) bool   // 立即从队列摘除
  ```

  ```go
  // internal/pool/stats.go
  package pool

  // PoolStats 是账号池的对外快照(给 /healthz 与控制台用)。
  //
  // ⚠️ **定义在 pool 包里** —— 网关与热池都要用它,
  // 放这里就不用让网关 import 热池(那会把依赖方向倒过来)。
  type PoolStats struct {
      // States 是各状态的账号数。
      States map[Status]int
      // Queued 是内存队列里的账号数。
      Queued int
      // InFlight 是正在处理请求的账号数。
      InFlight int
      // WaterMark 是队列的目标水位。
      WaterMark int
      // Available 是可领用的账号数(fresh)。
      Available int
      // PendingRefresh / PendingRetire 是两条 worker 通道里的待办数。
      PendingRefresh int
      PendingRetire  int
      // Dropped 是「通道满了被丢弃的投递数」。
      Dropped uint64
  }
  ```

- [ ] **Step 1: 写失败测试**

`internal/hotpool/hotpool_test.go`：

```go
package hotpool

import (
	"context"
	"testing"
	"time"

	"gptimg2/internal/pool"
	poolsqlite "gptimg2/internal/pool/sqlite"
)

// newStore 开一个内存库并塞一个可用账号。
func newStore(t *testing.T, email string, used int) (pool.Store, int64) {
	t.Helper()
	st, err := poolsqlite.Open(":memory:")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { st.Close() })
	id, err := st.InsertAccount(context.Background(), pool.Account{
		Email: email, Status: pool.StatusFresh, FingerprintID: 1,
		DeviceID: "dev-" + email, UsedCount: used,
	})
	if err != nil {
		t.Fatal(err)
	}
	return st, id
}

func TestAcquire出队并把DB标成in_use(t *testing.T) {
	st, id := newStore(t, "a@example.com", 0)
	p := New(st, Options{Now: time.Now})
	lease, err := p.Acquire(context.Background(), nil)
	if err != nil {
		t.Fatalf("Acquire: %v", err)
	}
	if lease.Account.ID != id {
		t.Fatalf("拿到的号 = %d, 想要 %d", lease.Account.ID, id)
	}
	acc, err := st.GetAccount(context.Background(), id)
	if err != nil {
		t.Fatal(err)
	}
	if acc.Status != pool.StatusInUse {
		t.Fatalf("DB 状态 = %q, 想要 in_use", acc.Status)
	}
}

func TestAcquire池空返回ErrNoAvailableAccount(t *testing.T) {
	st, _ := newStore(t, "a@example.com", 0)
	p := New(st, Options{Now: time.Now})
	// 先把号摘掉,池子就是空的
	if err := st.SetStatus(context.Background(), 1, pool.StatusDisabled, time.Time{}, ""); err != nil {
		t.Fatal(err)
	}
	_, err := p.Acquire(context.Background(), nil)
	if err == nil {
		t.Fatal("池空时应当报错")
	}
}

func TestRelease成功回队列(t *testing.T) {
	st, id := newStore(t, "a@example.com", 0)
	p := New(st, Options{Now: time.Now})
	lease, err := p.Acquire(context.Background(), nil)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := p.Release(context.Background(), lease, pool.TriggerSuccess, pool.Params{Now: time.Now()}); err != nil {
		t.Fatalf("Release: %v", err)
	}
	// 回队列是同步的 ⇒ 队列长度应当回到 1
	if got := p.Stats().Queued; got != 1 {
		t.Fatalf("队列长度 = %d, 想要 1", got)
	}
}

func TestRelease401丢快照并投续期通道(t *testing.T) {
	st, id := newStore(t, "a@example.com", 0)
	p := New(st, Options{Now: time.Now, Refresher: fakeRefresher{}})
	lease, err := p.Acquire(context.Background(), nil)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := p.Release(context.Background(), lease, pool.TriggerUnauthorized, pool.Params{Now: time.Now()}); err != nil {
		t.Fatalf("Release: %v", err)
	}
	if got := p.Stats().Queued; got != 0 {
		t.Fatalf("401 之后队列长度 = %d, 想要 0", got)
	}
	if got := p.Stats().PendingRefresh; got != 1 {
		t.Fatalf("待续期数 = %d, 想要 1", got)
	}
}
```

⚠️ `PoolStats` 还要加一个 `PendingRefresh int` 与 `PendingRetire int`（控制台/测试要看「投了多少单」）。

- [ ] **Step 2: 跑测试确认失败**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/hotpool/... -count=1
```

- [ ] **Step 3: 写实现**

`internal/hotpool/hotpool.go`：

```go
// Package hotpool 是内存热池。
//
// ⚠️ **它顶替的是 pool.Scheduler** —— 取号不再查 DB,不再用 DB 租约;
// SQLite 只做「状态与凭据的真源」,由补货器与后台 worker 异步维护。
//
// ⚠️ **本包实现 gateway.AccountPool** —— 方法名与签名逐字相同,
// 所以网关层一行都不用改。
package hotpool

import (
	"context"
	"errors"
	"log"
	"sync"
	"sync/atomic"
	"time"

	"gptimg2/internal/pool"
	"gptimg2/internal/queue"
)

// Options 是热池的可调项。
type Options struct {
	// Now 是时钟;nil ⇒ time.Now。
	Now func() time.Time
	// Logger 是日志;nil ⇒ 丢弃。
	Logger *log.Logger
	// Concurrency 是并发上界;水位 = Concurrency * ResidentRatio。
	Concurrency int
	// ResidentRatio 是水位倍数;<=0 ⇒ 3。
	ResidentRatio int
	// RefillInterval 是补货器的定时周期;<=0 ⇒ 1s。
	RefillInterval time.Duration
	// RefillBackoffMax 是补不到号时的退避上限;<=0 ⇒ 30s。
	RefillBackoffMax time.Duration
	// TokenRefreshBefore 是「剩余不到这个时长就提前续期」;<=0 ⇒ 24h。
	TokenRefreshBefore time.Duration
	// TokenTTLMargin 是「剩余有效期低于此值就不发出去」;<=0 ⇒ 5m。
	TokenTTLMargin time.Duration
	// ForbiddenThreshold 是 403 次数阈值;<0 ⇒ 0(只累计不封号)。
	ForbiddenThreshold int
	// SuspectWindow 是 403 嫌疑窗口;<=0 ⇒ 30m。
	SuspectWindow time.Duration
	// ChannelSize 是 worker 通道容量;<=0 ⇒ 1024。
	ChannelSize int
	// RefreshTimeout 是单次续期的最长时长;<=0 ⇒ 30s。
	//
	// ⚠️ **停机时的 drain 必须 >= 这个值** —— 在飞的那一轮续期被截断,
	// 上游已经轮换了 refresh_token、新 token 落不了库 ⇒ 号被判死。
	RefreshTimeout time.Duration
	// RetireTimeout 是单次退场处理(落状态)的最长时长;<=0 ⇒ 10s。
	RetireTimeout time.Duration
	// QuotaTimeout 是单次查额度的最长时长;<=0 ⇒ 15s。
	QuotaTimeout time.Duration
	// InspectorInterval 是定期巡查的周期;<=0 ⇒ 5s。
	InspectorInterval time.Duration
	// InspectorBatch 是巡查一轮最多处理几条;<=0 ⇒ 5。
	InspectorBatch int
	// WatchdogInterval 是看门狗的检查周期;<=0 ⇒ 10s。
	WatchdogInterval time.Duration
	// WatchdogTimeout 是「超过这个时间没心跳就判定卡住」;<=0 ⇒ 60s。
	WatchdogTimeout time.Duration
	// WatchdogRestartLimit 是连续重启失败几次就退出进程;<=0 ⇒ 3。
	WatchdogRestartLimit int
	// WatchdogRestartGrace 是「等旧循环退出」的上限;<=0 ⇒ 10s。
	WatchdogRestartGrace time.Duration
	// Refresher 是续期器;nil ⇒ 不做续期(401 的号只能等人工)。
	Refresher pool.TokenRefresher
	// Prober 是额度查询器;nil ⇒ 429 一律按 cooldown 处理。
	Prober pool.QuotaProber
}

// Pool 是内存热池。
type Pool struct {
	store     pool.Store
	queue     *queue.Queue[pool.Account]
	opts      Options
	now       func() time.Time
	logger    *log.Logger
	refresher pool.TokenRefresher
	prober    pool.QuotaProber

	// refreshCh / retireCh 是两条 worker 通道(规格 §6.5)。
	refreshCh chan refreshJob
	retireCh  chan retireJob

	// mu 保护下面这几个集合。
	mu sync.Mutex
	// inFlight 是「正在处理请求」的账号 id —— 孤儿比对要用。
	inFlight map[int64]bool
	// loading 是「正在被补货器装载」的账号 id —— 孤儿比对要用。
	//
	// ⚠️ **为什么要有它** —— 补货器先写 DB(in_use)再推队列,
	// 这中间有一小段「DB 说 in_use、队列里还没有」的窗口;
	// 巡查的孤儿清理正好撞上就会把它复位成 fresh ⇒ 同一个号被捞两次。
	loading map[int64]bool

	// pendingRefresh / pendingRetire 是通道里的待办数(给 Stats 看)。
	pendingRefresh atomic.Int64
	pendingRetire  atomic.Int64
	// dropped 是「通道满了被丢弃的投递数」—— 一个静默的坑,必须能看见。
	dropped atomic.Uint64

	// backoff 是补货器的退避时长。
	backoff atomic.Int64

	// loopStops / loopDones 记着每个 worker 循环的「停止」与「结束」信号 ——
	// 看门狗要靠它们做「就地重启」(先停旧的,再起新的)。
	loopStops map[string]context.CancelFunc
	loopDones map[string]chan struct{}
	// beats 记着每个 worker 循环的心跳。
	beats map[string]*beat
}

// New 造一个热池。
func New(store pool.Store, opts Options) *Pool {
	if opts.Now == nil {
		opts.Now = time.Now
	}
	if opts.Logger == nil {
		opts.Logger = log.New(io.Discard, "", 0)
	}
	if opts.ResidentRatio <= 0 {
		opts.ResidentRatio = 3
	}
	if opts.RefillInterval <= 0 {
		opts.RefillInterval = time.Second
	}
	if opts.RefillBackoffMax <= 0 {
		opts.RefillBackoffMax = 30 * time.Second
	}
	if opts.TokenRefreshBefore <= 0 {
		opts.TokenRefreshBefore = 24 * time.Hour
	}
	if opts.TokenTTLMargin <= 0 {
		opts.TokenTTLMargin = 5 * time.Minute
	}
	if opts.SuspectWindow <= 0 {
		opts.SuspectWindow = pool.DefaultSuspectWindow
	}
	if opts.ChannelSize <= 0 {
		opts.ChannelSize = 1024
	}
	if opts.RefreshTimeout <= 0 {
		opts.RefreshTimeout = 30 * time.Second
	}
	if opts.RetireTimeout <= 0 {
		opts.RetireTimeout = 10 * time.Second
	}
	if opts.QuotaTimeout <= 0 {
		opts.QuotaTimeout = 15 * time.Second
	}
	if opts.InspectorInterval <= 0 {
		opts.InspectorInterval = 5 * time.Second
	}
	if opts.InspectorBatch <= 0 {
		opts.InspectorBatch = 5
	}
	if opts.WatchdogInterval <= 0 {
		opts.WatchdogInterval = 10 * time.Second
	}
	if opts.WatchdogTimeout <= 0 {
		opts.WatchdogTimeout = 60 * time.Second
	}
	if opts.WatchdogRestartLimit <= 0 {
		opts.WatchdogRestartLimit = 3
	}
	if opts.WatchdogRestartGrace <= 0 {
		opts.WatchdogRestartGrace = 10 * time.Second
	}
	p := &Pool{
		store:     store,
		queue:     queue.New[pool.Account](0), // 无界:队列长度由补货器的水位控制
		opts:      opts,
		now:       opts.Now,
		logger:    opts.Logger,
		refresher: opts.Refresher,
		prober:    opts.Prober,
		refreshCh: make(chan refreshJob, opts.ChannelSize),
		retireCh:  make(chan retireJob, opts.ChannelSize),
		inFlight:  map[int64]bool{},
		loading:   map[int64]bool{},
	}
	return p
}

// waterMark 是队列水位。
func (p *Pool) waterMark() int {
	c := p.opts.Concurrency
	if c <= 0 {
		c = 1
	}
	return c * p.opts.ResidentRatio
}

// Acquire 取一个账号。
//
// ⚠️ **不查 DB** —— 直接从内存队列出队。
// ⚠️ **candidates 参数忽略** —— 生产路径上它永远是 nil(网关只有一处调用)。
func (p *Pool) Acquire(ctx context.Context, candidates []int64) (pool.Lease, error) {
	for {
		if err := ctx.Err(); err != nil {
			return pool.Lease{}, err
		}
		if p.queue.Len() == 0 {
			// ⚠️ **池空 ⇒ 同步补一次货** —— 一次有界查询,毫秒级。
			// 补上了就用;补不上才 503(不排队等号)。
			if _, err := p.refill(ctx); err != nil {
				p.logger.Printf("补货失败: %v", err)
			}
			if p.queue.Len() == 0 {
				return pool.Lease{}, pool.ErrNoAvailableAccount
			}
		}
		acc, err := p.queue.PopWait(ctx)
		if err != nil {
			if errors.Is(err, queue.ErrClosed) {
				return pool.Lease{}, pool.ErrNoAvailableAccount
			}
			return pool.Lease{}, err
		}
		// ⚠️ **出队二次校验** —— token 快过期的不发出去,丢给续期通道,换下一个。
		if !p.tokenUsable(acc) {
			p.postRefresh(refreshJob{Account: acc})
			continue
		}
		p.markInFlight(acc.ID, true)
		return pool.Lease{Account: acc}, nil
	}
}

// tokenUsable 判断这个号现在能不能发出去。
//
// ⚠️ **过期时刻未知 ⇒ 放行** —— 零值不是「已过期」,
// 真的过期了会返回 401,那一道防线不能省。
func (p *Pool) tokenUsable(acc pool.Account) bool {
	if acc.AccessTokenExpiresAt.IsZero() {
		return true
	}
	return p.now().Add(p.opts.TokenTTLMargin).Before(acc.AccessTokenExpiresAt)
}

// Release 归还账号并把状态落下去。
//
// ⚠️ **纯内存状态机 + 异步落库** —— 请求线程不等 SQLite 写锁。
// ⚠️ **返回的 Transition 是本地算出来的** —— 网关不消费它(网关丢弃返回值)。
func (p *Pool) Release(ctx context.Context, lease pool.Lease, trigger pool.Trigger, params pool.Params) (pool.Transition, error) {
	acc := lease.Account
	if params.Now.IsZero() {
		params.Now = p.now()
	}
	if params.ForbiddenThreshold == 0 {
		params.ForbiddenThreshold = p.opts.ForbiddenThreshold
	}
	if params.SuspectWindow == 0 {
		params.SuspectWindow = p.opts.SuspectWindow
	}
	tr, err := acc.Step(trigger, params)
	if err != nil {
		return pool.Transition{}, err
	}
	p.markInFlight(acc.ID, false)

	switch trigger {
	case pool.TriggerSuccess, pool.TriggerContentPolicy:
		// ⚠️ **回队列是同步的** —— 内存操作,微秒级。
		// 落库是异步的(投给退场通道)。
		p.queue.Push(acc)
		p.postRetire(retireJob{Account: acc, Trigger: trigger, Params: params})
	case pool.TriggerTransient:
		// ⚠️ **丢弃快照,但状态不变(回 fresh)** —— 号本身没问题。
		p.postRetire(retireJob{Account: acc, Trigger: trigger, Params: params})
	case pool.TriggerUnauthorized:
		// ⚠️ **401 ⇒ 丢快照,投续期通道** —— 续期成功后由续期消费者推回队列。
		p.postRefresh(refreshJob{Account: acc, Force: true})
	default:
		// 403 / 429 / 额度用完 ⇒ 退场通道
		p.postRetire(retireJob{Account: acc, Trigger: trigger, Params: params})
	}
	return tr, nil
}

// postRefresh 投递一条续期任务。
//
// ⚠️ **通道满了 ⇒ 丢弃 + 计数,绝不阻塞请求线程** ——
// 请求线程只投递不等(规格 §6.5.6)。
func (p *Pool) postRefresh(job refreshJob) {
	select {
	case p.refreshCh <- job:
		p.pendingRefresh.Add(1)
	default:
		p.dropped.Add(1)
		p.logger.Printf("续期通道满了,丢弃一条投递(累计丢弃 %d)", p.dropped.Load())
	}
}

// postRetire 投递一条退场任务。
func (p *Pool) postRetire(job retireJob) {
	select {
	case p.retireCh <- job:
		p.pendingRetire.Add(1)
	default:
		p.dropped.Add(1)
		p.logger.Printf("退场通道满了,丢弃一条投递(累计丢弃 %d)", p.dropped.Load())
	}
}

// markInFlight 记/清「正在处理请求」。
func (p *Pool) markInFlight(id int64, on bool) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if on {
		p.inFlight[id] = true
	} else {
		delete(p.inFlight, id)
	}
}

// Stats 返回对外快照。
func (p *Pool) Stats() pool.PoolStats {
	p.mu.Lock()
	inflight := len(p.inFlight)
	p.mu.Unlock()
	st := pool.PoolStats{
		Queued:         p.queue.Len(),
		InFlight:       inflight,
		WaterMark:      p.waterMark(),
		PendingRefresh: int(p.pendingRefresh.Load()),
		PendingRetire:  int(p.pendingRetire.Load()),
		Dropped:        p.dropped.Load(),
		States:         map[pool.Status]int{},
	}
	// ⚠️ **状态计数要查一次 DB** —— 这是控制台与 /healthz 要的东西。
	// ⇒ Stats() 会走一次库;调用方别在热路径上频繁调它。
	if accs, err := p.store.ListAccounts(context.Background()); err == nil {
		for _, acc := range accs {
			st.States[acc.Status]++
			if acc.Status == pool.StatusFresh {
				st.Available++
			}
		}
	}
	return st
}

// Remove 立即从队列里摘掉一个账号(控制台用)。
func (p *Pool) Remove(id int64) bool {
	return p.queue.RemoveFirst(func(a pool.Account) bool { return a.ID == id })
}
```


`internal/hotpool/refill.go`（补货器）：

```go
package hotpool

import (
	"context"
	"time"

	"gptimg2/internal/pool"
)

// refill 从 SQLite 捞一批可用账号进队列。
//
// ⚠️ **写序:先落库,再推队列** ——
// 反过来的话,DB 写失败时队列里已经有一个「DB 说 fresh」的号,
// 补货器下一轮会把它再捞一次 ⇒ **同一个号同时被发出去两次**。
//
// ⚠️ **推队列前把 id 记进 loading** —— 巡查的孤儿清理要跳过它们
// (DB 已写 in_use、队列里还没有的那一小段窗口)。
func (p *Pool) refill(ctx context.Context) (int, error) {
	need := p.waterMark() - p.queue.Len()
	if need <= 0 {
		return 0, nil
	}
	accs, err := p.store.ListLoadable(ctx, need, p.now())
	if err != nil {
		return 0, err
	}
	if len(accs) == 0 {
		return 0, nil
	}
	loaded := make([]pool.Account, 0, len(accs))
	for _, acc := range accs {
		tr, err := acc.Step(pool.TriggerLeased, pool.Params{Now: p.now()})
		if err != nil {
			p.logger.Printf("账号 %d 的状态迁移失败: %v", acc.ID, err)
			continue
		}
		acc.Status = tr.Next
		acc.StatusUntil = tr.Until
		p.markLoading(acc.ID, true)
		loaded = append(loaded, acc)
	}
	if len(loaded) == 0 {
		return 0, nil
	}
	// ⚠️ **一个事务写完** —— 状态与 used_count 一起落。
	err = p.store.WithTx(ctx, func(tx pool.Store) error {
		for _, acc := range loaded {
			if err := tx.SetStatus(ctx, acc.ID, pool.StatusInUse, time.Time{}, ""); err != nil {
				return err
			}
			if err := tx.IncrementUsed(ctx, acc.ID); err != nil {
				return err
			}
		}
		return nil
	})
	if err != nil {
		for _, acc := range loaded {
			p.markLoading(acc.ID, false)
		}
		return 0, err
	}
	for _, acc := range loaded {
		p.queue.Push(acc)
		p.markLoading(acc.ID, false)
	}
	return len(loaded), nil
}

// markLoading 记/清「正在装载」。
func (p *Pool) markLoading(id int64, on bool) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if on {
		p.loading[id] = true
	} else {
		delete(p.loading, id)
	}
}
```

- [ ] **Step 4: 跑测试 + 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/hotpool/... -count=1 -race && go build ./... && go vet ./...
git add internal/hotpool internal/pool/stats.go
git commit -m "feat(hotpool): 内存热池核心(快照 / 补货器 / Acquire / Release)

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---
### Task 3.5 —— `internal/hotpool`：续期 / 退场消费者 + 429 查额度

**Files:**
- Create: `internal/hotpool/worker.go`
- Create: `internal/hotpool/worker_test.go`

**Interfaces:**
- Consumes: Task 3.4 的 `Pool`、`refreshCh`、`retireCh`
- Produces:
  ```go
  // 内部类型
  type refreshJob struct {
      Account pool.Account
      // Force 为 true ⇒ 401 事件(必须续);false ⇒ 巡查(可跳过)。
      Force bool
  }

  type retireJob struct {
      Account pool.Account
      Trigger pool.Trigger
      Params  pool.Params
  }

  // Pool 的方法
  func (p *Pool) RunWorkers(ctx context.Context) error   // 起两个消费者,等 ctx 取消后收尾
  ```

- [ ] **Step 1: 写失败测试**

`internal/hotpool/worker_test.go`：

```go
package hotpool

import (
	"context"
	"testing"
	"time"

	"gptimg2/internal/pool"
)

// fakeRefresher 是一次就成功的续期器。
type fakeRefresher struct {
	calls int
	out   pool.RefreshOutcome
	err   error
}

func (f *fakeRefresher) RefreshTokens(ctx context.Context, acc pool.Account) (pool.RefreshOutcome, error) {
	f.calls++
	return f.out, f.err
}

// fakeProber 是一次就成功的额度查询器。
type fakeProber struct {
	calls int
	info  pool.QuotaInfo
	err   error
}

func (f *fakeProber) ProbeQuota(ctx context.Context, acc pool.Account) (pool.QuotaInfo, error) {
	f.calls++
	return f.info, f.err
}

func Test续期成功先落库后回队列(t *testing.T) {
	st, id := newStore(t, "a@example.com", 0)
	ref := &fakeRefresher{out: pool.RefreshOutcome{
		AccessToken: "new-at", RefreshToken: "new-rt",
		AccessExpiresAt: time.Now().Add(9 * 24 * time.Hour),
	}}
	p := New(st, Options{Now: time.Now, Refresher: ref})
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go p.RunWorkers(ctx)

	lease, err := p.Acquire(ctx, nil)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := p.Release(ctx, lease, pool.TriggerUnauthorized, pool.Params{Now: time.Now()}); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return p.Stats().Queued == 1 })

	acc, err := st.GetAccount(ctx, id)
	if err != nil {
		t.Fatal(err)
	}
	if acc.AccessToken != "new-at" {
		t.Fatalf("token 没落库: %q", acc.AccessToken)
	}
	if acc.Status != pool.StatusFresh {
		t.Fatalf("状态 = %q, 想要 fresh", acc.Status)
	}
	if acc.AccessTokenExpiresAt.IsZero() {
		t.Fatal("过期时刻没落库")
	}
}

func Test续期同一个号只续一次(t *testing.T) {
	st, _ := newStore(t, "a@example.com", 0)
	ref := &fakeRefresher{out: pool.RefreshOutcome{AccessToken: "x", RefreshToken: "y"}}
	p := New(st, Options{Now: time.Now, Refresher: ref})
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go p.RunWorkers(ctx)

	lease, err := p.Acquire(ctx, nil)
	if err != nil {
		t.Fatal(err)
	}
	// ⚠️ **同一个号投递两次** —— 二次判定必须让它只续一次。
	p.postRefresh(refreshJob{Account: lease.Account, Force: true})
	p.postRefresh(refreshJob{Account: lease.Account, Force: true})
	waitFor(t, func() bool { return ref.calls >= 1 })
	time.Sleep(50 * time.Millisecond)
	if ref.calls != 1 {
		t.Fatalf("续期次数 = %d, 想要 1", ref.calls)
	}
}

func Test429额度正常落fresh(t *testing.T) {
	st, id := newStore(t, "a@example.com", 0)
	rem := 7
	prober := &fakeProber{info: pool.QuotaInfo{Remaining: &rem}}
	p := New(st, Options{Now: time.Now, Prober: prober})
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go p.RunWorkers(ctx)

	lease, err := p.Acquire(ctx, nil)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := p.Release(ctx, lease, pool.TriggerRateLimited, pool.Params{Now: time.Now()}); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return prober.calls == 1 })
	waitFor(t, func() bool {
		acc, err := st.GetAccount(ctx, id)
		return err == nil && acc.Status == pool.StatusFresh
	})
}

func Test429额度为0落quota_exhausted(t *testing.T) {
	st, id := newStore(t, "a@example.com", 0)
	rem := 0
	reset := time.Now().Add(6 * time.Hour)
	prober := &fakeProber{info: pool.QuotaInfo{Remaining: &rem, ResetAt: reset}}
	p := New(st, Options{Now: time.Now, Prober: prober})
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go p.RunWorkers(ctx)

	lease, err := p.Acquire(ctx, nil)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := p.Release(ctx, lease, pool.TriggerRateLimited, pool.Params{Now: time.Now()}); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool {
		acc, err := st.GetAccount(ctx, id)
		return err == nil && acc.Status == pool.StatusQuotaExhausted
	})
	acc, _ := st.GetAccount(ctx, id)
	if !acc.StatusUntil.Equal(reset.UTC().Truncate(time.Second)) {
		t.Fatalf("status_until = %v, 想要 %v", acc.StatusUntil, reset)
	}
}

// waitFor 轮询等待条件成立。
//
// ⚠️ **不用 time.Sleep 判业务结果** —— 这里只等 worker 把活干完。
func waitFor(t *testing.T, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		if cond() {
			return
		}
		time.Sleep(5 * time.Millisecond)
	}
	t.Fatal("等待超时")
}
```

- [ ] **Step 2: 跑测试确认失败**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/hotpool/... -count=1
```

- [ ] **Step 3: 写 `internal/hotpool/worker.go`**

```go
package hotpool

import (
	"context"
	"errors"
	"time"

	"gptimg2/internal/pool"
)

// refreshJob 是一条续期任务。
type refreshJob struct {
	// Account 是账号快照。
	Account pool.Account
	// Force 为 true ⇒ 401 事件(必须续);false ⇒ 巡查(可跳过)。
	Force bool
}

// retireJob 是一条退场任务。
type retireJob struct {
	Account pool.Account
	Trigger pool.Trigger
	Params  pool.Params
}

// RunWorkers 起两个消费者:续期 + 退场。
//
// ⚠️ **各一个 goroutine** —— 单一消费者 ⇒ 同一个账号不可能被同时 refresh。
// ⚠️ **refresh_token 每次使用都轮换** —— 并发续期会把好号误判成 dead。
func (p *Pool) RunWorkers(ctx context.Context) error {
	go p.refreshLoop(ctx)
	go p.retireLoop(ctx)
	return nil
}

// refreshLoop 是续期消费者。
func (p *Pool) refreshLoop(ctx context.Context) {
	for {
		select {
		case <-ctx.Done():
			return
		case job := <-p.refreshCh:
			p.pendingRefresh.Add(-1)
			p.handleRefresh(ctx, job)
		}
	}
}

// handleRefresh 处理一条续期任务。
func (p *Pool) handleRefresh(ctx context.Context, job refreshJob) {
	if p.refresher == nil {
		return
	}
	// ⚠️ **二次判定** —— 巡查与 401 可能把同一个号塞了两次。
	// 重读 DB 看它现在的状态:已经不是 need_refresh 且 token 也不快过期 ⇒ 跳过。
	dbAcc, err := p.store.GetAccount(ctx, job.Account.ID)
	if err != nil {
		return
	}
	if !job.Force && !p.needsRefresh(dbAcc) {
		return
	}
	// ⚠️ **先把状态落成 need_refresh** —— 万一续期途中进程没了,
	// 这个号在库里是「待续期」,巡查下一轮会捡起来重试。
	if err := p.setStatus(ctx, dbAcc.ID, pool.StatusNeedRefresh, time.Time{}, "unauthorized"); err != nil {
		p.logger.Printf("账号 %d 标记待续期失败: %v", dbAcc.ID, err)
	}

	rctx, cancel := context.WithTimeout(ctx, p.opts.RefreshTimeout)
	defer cancel()
	out, err := p.refresher.RefreshTokens(rctx, dbAcc)
	if err != nil {
		// ⚠️ **续期失败但不是「凭据已废」⇒ 留在 need_refresh,等巡查重试**。
		p.logger.Printf("账号 %d 续期失败: %v", dbAcc.ID, err)
		_ = p.setStatus(ctx, dbAcc.ID, pool.StatusNeedRefresh, time.Time{}, "refresh_failed")
		return
	}
	if out.Dead {
		// ⚠️ **凭据已废 ⇒ dead** —— 只能人工重新导入。
		_ = p.setStatus(ctx, dbAcc.ID, pool.StatusDead, time.Time{}, out.Reason)
		p.forgetExit(dbAcc)
		return
	}
	// ⚠️ **先落库,后回队列** ——
	// 崩在「续期成功」与「落库」之间 ⇒ 新 token 丢了、旧 refresh token 已失效
	// ⇒ 这个号救不回来。先落库 ⇒ 崩了也还在库里(规格 §6.5.3)。
	err = p.store.WithTx(ctx, func(tx pool.Store) error {
		if err := tx.SetTokens(ctx, dbAcc.ID, out.AccessToken, out.RefreshToken); err != nil {
			return err
		}
		if err := tx.SetTokenExpiry(ctx, dbAcc.ID,
			out.AccessExpiresAt, out.RefreshEarliestRefreshAt, out.RefreshExpiresAt); err != nil {
			return err
		}
		return tx.SetStatus(ctx, dbAcc.ID, pool.StatusFresh, time.Time{}, "")
	})
	if err != nil {
		p.logger.Printf("账号 %d 续期结果落库失败: %v", dbAcc.ID, err)
		return
	}
	// 落库成功 ⇒ 更新快照并推回队列。
	fresh := dbAcc
	fresh.AccessToken = out.AccessToken
	fresh.RefreshToken = out.RefreshToken
	fresh.AccessTokenExpiresAt = out.AccessExpiresAt
	fresh.RefreshTokenEarliestRefreshAt = out.RefreshEarliestRefreshAt
	fresh.RefreshTokenExpiresAt = out.RefreshExpiresAt
	fresh.Status = pool.StatusFresh
	fresh.StatusUntil = time.Time{}
	p.queue.Push(fresh)
}

// needsRefresh 判断这个号现在是不是「该续期了」。
//
// ⚠️ **过期时刻未知 ⇒ 不续** —— 不知道就不猜;真过期了会 401。
func (p *Pool) needsRefresh(acc pool.Account) bool {
	if acc.AccessTokenExpiresAt.IsZero() {
		return false
	}
	return !p.now().Add(p.opts.TokenRefreshBefore).Before(acc.AccessTokenExpiresAt)
}

// retireLoop 是退场消费者。
func (p *Pool) retireLoop(ctx context.Context) {
	for {
		select {
		case <-ctx.Done():
			return
		case job := <-p.retireCh:
			p.pendingRetire.Add(-1)
			p.handleRetire(ctx, job)
		}
	}
}

// handleRetire 处理一条退场任务。
func (p *Pool) handleRetire(ctx context.Context, job retireJob) {
	if job.Trigger == pool.TriggerRateLimited {
		p.handleRateLimited(ctx, job)
		return
	}
	tr, err := job.Account.Step(job.Trigger, job.Params)
	if err != nil {
		p.logger.Printf("账号 %d 状态迁移失败: %v", job.Account.ID, err)
		return
	}
	if tr.CountForbidden {
		if _, err := p.store.IncrementForbidden(ctx, job.Account.ID); err != nil {
			p.logger.Printf("账号 %d 记 403 次数失败: %v", job.Account.ID, err)
		}
	}
	if err := p.setStatus(ctx, job.Account.ID, tr.Next, tr.Until, tr.Reason); err != nil {
		p.logger.Printf("账号 %d 落状态失败: %v", job.Account.ID, err)
	}
}

// handleRateLimited 处理 429。
//
// ⚠️ **每次 429 都查一次额度** ——
// 「额度用完」与「请求太频繁」是两回事,混为一谈会让号被无限期冷却。
func (p *Pool) handleRateLimited(ctx context.Context, job retireJob) {
	if p.prober == nil {
		// ⚠️ **查不了额度 ⇒ 不乱判** —— 按普通冷却处理。
		tr, err := job.Account.Step(pool.TriggerRateLimited, job.Params)
		if err != nil {
			return
		}
		_ = p.setStatus(ctx, job.Account.ID, tr.Next, tr.Until, tr.Reason)
		return
	}
	qctx, cancel := context.WithTimeout(ctx, p.opts.QuotaTimeout)
	defer cancel()
	q, err := p.prober.ProbeQuota(qctx, job.Account)
	if err != nil {
		// ⚠️ **查不到额度 ⇒ 不把它当额度用完** —— 落回 fresh,只记一句错误。
		p.logger.Printf("账号 %d 查额度失败: %v", job.Account.ID, err)
		_ = p.setStatus(ctx, job.Account.ID, pool.StatusFresh, time.Time{}, "quota_probe_failed")
		return
	}
	// ⚠️ **Remaining == nil 是「未知」不是「0」** ——
	// 把「未知」落成 0 会把健康号当成额度用完给下架(最贵的一类误判)。
	if q.Remaining != nil && *q.Remaining == 0 {
		until := q.ResetAt
		if until.IsZero() {
			until = p.now().Add(pool.DefaultQuotaCooldown)
		}
		_ = p.setStatus(ctx, job.Account.ID, pool.StatusQuotaExhausted, until, "quota_exhausted")
		return
	}
	// ⚠️ **额度正常 ⇒ 落 fresh,等取号器来取** ——
	// 它归还时 used_count 已 +1 ⇒ 补货器按 used_count 升序捞 ⇒ 排到后面去了。
	_ = p.setStatus(ctx, job.Account.ID, pool.StatusFresh, time.Time{}, "")
}

// setStatus 落一个状态。
func (p *Pool) setStatus(ctx context.Context, id int64, st pool.Status, until time.Time, reason string) error {
	return p.store.SetStatus(ctx, id, st, until, reason)
}

// forgetExit 把账号的出口记成「已跑过号」。
//
// ⚠️ **一号一出口** —— 死号用过的出口不能再给别的号。
func (p *Pool) forgetExit(acc pool.Account) {
	if acc.ProxyURL == "" {
		return
	}
	p.logger.Printf("账号 %d 退场,出口记为已跑过号", acc.ID)
}
```

- [ ] **Step 4: 跑测试**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/hotpool/... -count=1 -race
```

⚠️ `Test429额度为0落quota_exhausted` 里断言 `StatusUntil` 相等 —— sqlite 存的是**秒**，读出来是整秒 ⇒ 用 `reset.UTC().Truncate(time.Second)` 对齐。

- [ ] **Step 5: 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
git add internal/hotpool
git commit -m "feat(hotpool): 续期 / 退场消费者 + 429 查额度归因

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 3.6 —— `internal/hotpool`：定期巡查 + 看门狗

**Files:**
- Create: `internal/hotpool/inspector.go`
- Create: `internal/hotpool/watchdog.go`
- Create: `internal/hotpool/inspector_test.go`

**Interfaces:**
- Consumes: Task 3.4 / 3.5 的 `Pool`
- Produces:
  ```go
  // Pool 的方法
  func (p *Pool) RunInspector(ctx context.Context) error
  func (p *Pool) RunWatchdog(ctx context.Context) error

  // 供测试直接驱动
  func (p *Pool) inspectOnce(ctx context.Context) error
  ```

- [ ] **Step 1: 写失败测试**

`internal/hotpool/inspector_test.go`：

```go
package hotpool

import (
	"context"
	"testing"
	"time"

	"gptimg2/internal/pool"
)

func Test巡查清孤儿(t *testing.T) {
	st, id := newStore(t, "a@example.com", 0)
	// ⚠️ 手工把号设成 in_use,但它既不在队列里也不在 inFlight 里 ⇒ 孤儿。
	if err := st.SetStatus(context.Background(), id, pool.StatusInUse, time.Time{}, ""); err != nil {
		t.Fatal(err)
	}
	p := New(st, Options{Now: time.Now})
	if err := p.inspectOnce(context.Background()); err != nil {
		t.Fatalf("inspectOnce: %v", err)
	}
	acc, err := st.GetAccount(context.Background(), id)
	if err != nil {
		t.Fatal(err)
	}
	if acc.Status != pool.StatusFresh {
		t.Fatalf("孤儿状态 = %q, 想要 fresh", acc.Status)
	}
}

func Test巡查不清队列里的号(t *testing.T) {
	st, id := newStore(t, "a@example.com", 0)
	p := New(st, Options{Now: time.Now})
	if _, err := p.Acquire(context.Background(), nil); err != nil {
		t.Fatal(err)
	}
	// 队列里那个号在 DB 里是 in_use ⇒ 不是孤儿
	if err := p.inspectOnce(context.Background()); err != nil {
		t.Fatal(err)
	}
	acc, _ := st.GetAccount(context.Background(), id)
	if acc.Status != pool.StatusInUse {
		t.Fatalf("状态 = %q, 想要 in_use", acc.Status)
	}
}

func Test巡查找待续期的号(t *testing.T) {
	st, id := newStore(t, "a@example.com", 0)
	soon := time.Now().Add(time.Hour)
	if err := st.SetTokenExpiry(context.Background(), id, soon, soon, soon); err != nil {
		t.Fatal(err)
	}
	p := New(st, Options{Now: time.Now, TokenRefreshBefore: 24 * time.Hour})
	if err := p.inspectOnce(context.Background()); err != nil {
		t.Fatal(err)
	}
	if got := p.Stats().PendingRefresh; got != 1 {
		t.Fatalf("待续期数 = %d, 想要 1", got)
	}
}

func Test巡查到期回池(t *testing.T) {
	st, id := newStore(t, "a@example.com", 0)
	past := time.Now().Add(-time.Hour)
	if err := st.SetStatus(context.Background(), id, pool.StatusCooldown, past, ""); err != nil {
		t.Fatal(err)
	}
	p := New(st, Options{Now: time.Now})
	if err := p.inspectOnce(context.Background()); err != nil {
		t.Fatal(err)
	}
	acc, _ := st.GetAccount(context.Background(), id)
	if acc.Status != pool.StatusFresh {
		t.Fatalf("状态 = %q, 想要 fresh", acc.Status)
	}
}
```

- [ ] **Step 2: 写 `internal/hotpool/inspector.go`**

```go
package hotpool

import (
	"context"
	"time"

	"gptimg2/internal/pool"
)

// RunInspector 起定期巡查循环。
//
// ⚠️ **周期短、每轮条数少** —— 5s 一轮、每轮 ≤5 条,
// 频率不高、只接触少量账号,不占 CPU。
func (p *Pool) RunInspector(ctx context.Context) error {
	ticker := time.NewTicker(p.opts.InspectorInterval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return nil
		case <-ticker.C:
			if err := p.inspectOnce(ctx); err != nil {
				p.logger.Printf("巡查出错: %v", err)
			}
		}
	}
}

// inspectOnce 跑一轮巡查。
//
// ⚠️ **三件事,每件最多 InspectorBatch 条**。
func (p *Pool) inspectOnce(ctx context.Context) error {
	batch := p.opts.InspectorBatch
	if batch <= 0 {
		batch = 5
	}
	if err := p.reclaimOrphans(ctx, batch); err != nil {
		return err
	}
	if err := p.findExpiring(ctx, batch); err != nil {
		return err
	}
	return p.recoverExpired(ctx, batch)
}

// reclaimOrphans 清孤儿。
//
// ⚠️ **比对集 = 队列里的 ∪ inFlight 的 ∪ 正在装载的** ——
// 只比队列会把「正在生图」和「正在装载」的号误判成孤儿。
func (p *Pool) reclaimOrphans(ctx context.Context, batch int) error {
	inUse, err := p.store.ListInUse(ctx, batch)
	if err != nil {
		return err
	}
	if len(inUse) == 0 {
		return nil
	}
	live := map[int64]bool{}
	for _, acc := range p.queue.Snapshot() {
		live[acc.ID] = true
	}
	p.mu.Lock()
	for id := range p.inFlight {
		live[id] = true
	}
	for id := range p.loading {
		live[id] = true
	}
	p.mu.Unlock()

	for _, acc := range inUse {
		if live[acc.ID] {
			continue
		}
		// ⚠️ **复位为 fresh** —— 它已经不在任何地方了,卡在 in_use 就是永久消失。
		if err := p.setStatus(ctx, acc.ID, pool.StatusFresh, time.Time{}, "orphan_reset"); err != nil {
			p.logger.Printf("孤儿账号 %d 复位失败: %v", acc.ID, err)
		}
	}
	return nil
}

// findExpiring 找「token 快过期」的号,投给续期通道。
//
// ⚠️ **这是续期的第二个事件源** ——
// 躺着没被用过的号没有 401 事件源,不主动刷就是静默过期。
func (p *Pool) findExpiring(ctx context.Context, batch int) error {
	before := p.now().Add(p.opts.TokenRefreshBefore)
	accs, err := p.store.ListExpiringTokens(ctx, before, batch)
	if err != nil {
		return err
	}
	for _, acc := range accs {
		p.postRefresh(refreshJob{Account: acc})
	}
	return nil
}

// recoverExpired 把到期的状态放回 fresh。
func (p *Pool) recoverExpired(ctx context.Context, batch int) error {
	accs, err := p.store.ListExpired(ctx, p.now(), batch)
	if err != nil {
		return err
	}
	for _, acc := range accs {
		tr, err := acc.Step(pool.TriggerTimeElapsed, pool.Params{Now: p.now()})
		if err != nil {
			continue
		}
		if err := p.setStatus(ctx, acc.ID, tr.Next, tr.Until, tr.Reason); err != nil {
			p.logger.Printf("账号 %d 到期回池失败: %v", acc.ID, err)
		}
	}
	return nil
}
```


- [ ] **Step 3: 写 `internal/hotpool/watchdog.go`**

```go
package hotpool

import (
	"context"
	"errors"
	"os"
	"sync/atomic"
	"time"
)

// beat 是一个 worker 循环的心跳。
type beat struct {
	// last 是最后一次心跳的 Unix 纳秒。
	last atomic.Int64
}

func (b *beat) mark(now time.Time) {
	b.last.Store(now.UnixNano())
}

func (b *beat) stale(now time.Time, timeout time.Duration) bool {
	v := b.last.Load()
	if v == 0 {
		return true
	}
	return now.Sub(time.Unix(0, v)) > timeout
}

// watchdog 盯住两个 worker 循环。
type watchdog struct {
	pool    *Pool
	refresh *beat
	retire  *beat
	// restartRefresh / restartRetire 负责「就地重启」某个循环。
	restartRefresh func() error
	restartRetire  func() error
	// fails 是连续失败次数。
	failsRefresh atomic.Int64
	failsRetire  atomic.Int64
}

// RunWatchdog 起看门狗循环。
//
// ⚠️ **策略 (c):先就地重启,重启不了才退出** ——
// 进程重启后启动复位会把 in_use 放回 fresh,池子自动恢复。
func (p *Pool) RunWatchdog(ctx context.Context) error {
	wd := &watchdog{
		pool:    p,
		refresh: &beat{},
		retire:  &beat{},
	}
	wd.restartRefresh = func() error { return p.restartLoop(ctx, "refresh") }
	wd.restartRetire = func() error { return p.restartLoop(ctx, "retire") }

	ticker := time.NewTicker(p.opts.WatchdogInterval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return nil
		case <-ticker.C:
			wd.check(ctx, "refresh", wd.refresh, wd.restartRefresh, &wd.failsRefresh)
			wd.check(ctx, "retire", wd.retire, wd.restartRetire, &wd.failsRetire)
		}
	}
}

// check 检查一个 worker 的心跳。
func (w *watchdog) check(ctx context.Context, name string, b *beat, restart func() error, fails *atomic.Int64) {
	if !b.stale(w.pool.now(), w.pool.opts.WatchdogTimeout) {
		fails.Store(0)
		return
	}
	w.pool.logger.Printf("worker %s 没有心跳(超过 %s),尝试就地重启", name, w.pool.opts.WatchdogTimeout)
	if err := restart(); err != nil {
		n := fails.Add(1)
		w.pool.logger.Printf("worker %s 重启失败(连续 %d 次): %v", name, n, err)
		if n >= int64(w.pool.opts.WatchdogRestartLimit) {
			// ⚠️ **连续重启不了 ⇒ 退出** —— 让 supervisor 拉起整个进程。
			// 启动复位会把 in_use 放回 fresh,池子自动恢复。
			w.pool.logger.Printf("worker %s 连续重启 %d 次失败,退出进程", name, n)
			os.Exit(1)
		}
		return
	}
	fails.Store(0)
	w.pool.logger.Printf("worker %s 已就地重启", name)
}

// restartLoop 重启一个 worker 循环。
//
// ⚠️ **先停旧的再起新的** —— 两个消费者同时消费同一个 channel
// 会让旧世代偷走一条任务。
func (p *Pool) restartLoop(ctx context.Context, name string) error {
	stop, ok := p.loopStops[name]
	if !ok {
		return errors.New("没有这个 worker 循环")
	}
	stop()
	select {
	case <-p.loopDones[name]:
	case <-time.After(p.opts.WatchdogRestartGrace):
		return errors.New("旧的 worker 循环退不出来")
	}
	return p.startLoop(ctx, name)
}
```

⚠️ `Pool` 要加两个字段 `loopStops map[string]context.CancelFunc` 与 `loopDones map[string]chan struct{}`，并在 `RunWorkers` / `startLoop` 里维护。

`startLoop` 的形态：

```go
// startLoop 起一个 worker 循环,并记住它的停止与结束信号。
//
// ⚠️ **循环体每轮打一次心跳** —— 看门狗靠它判断「还活着没」。
func (p *Pool) startLoop(ctx context.Context, name string) error {
	lctx, cancel := context.WithCancel(ctx)
	done := make(chan struct{})
	p.mu.Lock()
	if p.loopStops == nil {
		p.loopStops = map[string]context.CancelFunc{}
		p.loopDones = map[string]chan struct{}{}
	}
	p.loopStops[name] = cancel
	p.loopDones[name] = done
	p.mu.Unlock()

	go func() {
		defer close(done)
		switch name {
		case "refresh":
			p.refreshLoopWithBeat(lctx, p.beats["refresh"])
		case "retire":
			p.retireLoopWithBeat(lctx, p.beats["retire"])
		}
	}()
	return nil
}
```

⚠️ **心跳要打在「每轮循环」上** —— 即 `for { select { case job := <-ch: 处理 } }` 每次循环都 `beat.mark(now)`。
⚠️ **心跳要在处理之前打** —— 否则一个卡在网络调用的任务会让心跳停更（那正是我们要发现的情况）。

- [ ] **Step 4: 跑测试 + 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/hotpool/... -count=1 -race && go build ./... && go vet ./...
git add internal/hotpool
git commit -m "feat(hotpool): 定期巡查(清孤儿 / 找待续期 / 到期回池)+ 看门狗就地重启

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 3.7 —— 装配：网关换池 + 补货器常驻 + `/v1/usage` + `/healthz`

**Files:**
- Modify: `cmd/gptimg2/main.go`（`buildServer` 换池；起补货器 / worker / 巡查 / 看门狗；`runServe` 收尾）
- Modify: `cmd/gptimg2/worker.go`（删掉 `RefreshWorker` / `ExpiryScanner` 的接线，保留 `QuotaChecker`）
- Modify: `internal/gateway/server.go`（加两个路由）
- Modify: `internal/gateway/server_test.go`（补两个路由的用例）

**Interfaces:**
- Consumes: `internal/hotpool`、`internal/config`、`internal/pool`
- Produces（**新增的命令行开关**，全部有默认值，命令行覆盖配置文件）：

| 开关 | 默认 | 对应 `hotpool.Options` 字段 |
|---|---|---|
| `-resident-ratio` | `3` | `ResidentRatio` |
| `-refill-interval` | `1s` | `RefillInterval` |
| `-refill-backoff-max` | `30s` | `RefillBackoffMax` |
| `-token-refresh-before` | `24h` | `TokenRefreshBefore` |
| `-token-ttl-margin` | `5m` | `TokenTTLMargin` |
| `-worker-channel-size` | `1024` | `ChannelSize` |
| `-refresh-timeout` | `30s` | `RefreshTimeout` |
| `-retire-timeout` | `10s` | `RetireTimeout` |
| `-quota-check-timeout` | `15s` | `QuotaTimeout` |
| `-inspector-interval` | `5s` | `InspectorInterval` |
| `-inspector-batch` | `5` | `InspectorBatch` |
| `-watchdog-interval` | `10s` | `WatchdogInterval` |
| `-watchdog-timeout` | `60s` | `WatchdogTimeout` |
| `-watchdog-restart-limit` | `3` | `WatchdogRestartLimit` |

⚠️ **`-worker-drain` 的默认值从 `30s` 改成 `60s`** ——
// 单次续期超时 30s ⇒ 在飞的那一轮最长 30s ⇒ drain 必须大于它。
// （gptrgtry 的默认值 30s 小于它自己的续期超时，是它自己注释里承认的风险。）

⚠️ **「时长」类开关用 `time.Duration` 解析** —— 沿用 gptrgtry 的 `fs.DurationVar`，
不要新造一套解析。
  ```go
  // internal/gateway/server.go 的 ServerOptions 新增两个字段
  type ServerOptions struct {
      // ...原有字段不动...
      // UsageQuerier 供 GET /v1/usage 用;nil ⇒ 该路由 404。
      UsageQuerier *UsageQuerier
      // PoolStats 供 GET /healthz 用;nil ⇒ 该路由 404。
      //
      // ⚠️ **用回调而不是 import 热池** —— 网关 import 热池会把依赖方向倒过来。
      PoolStats func() pool.PoolStats
  }
  ```

  ⚠️ **`Server` 结构体要同步加两个字段**：`usageQuerier *UsageQuerier` 与 `poolStats func() pool.PoolStats`，
  并在 `NewServer` 里从 `ServerOptions` 拷过来 —— 零值 ⇒ 那两个路由 404，**既有行为一字不变**。

- [ ] **Step 1: 写失败测试**

`internal/gateway/server_test.go` 里加两条：

```go
func TestHealthz返回池状态(t *testing.T) {
	// 起一个 Server,PollStats 返回一个固定的 pool.PoolStats,
	// GET /healthz ⇒ 200 且 body 里含 states 与 queued。
	// ⚠️ 沿用本文件既有的假池子 / 假客户端写法。
}

func TestUsage返回该令牌的用量(t *testing.T) {
	// 起一个 UsageQuerier(假 store),GET /v1/usage ⇒ 200 且 body 里含 images。
}
```

- [ ] **Step 2: 加两个路由**

`internal/gateway/server.go` 的 `ServeHTTP`（现在是路径字面比较）改成：

```go
	switch r.URL.Path {
	case gateway.ImagesPath:
		if r.Method != http.MethodPost {
			writeError(w, http.StatusMethodNotAllowed, "invalid_request_error", "该端点只支持 POST")
			return
		}
		s.handleImages(w, r)
	case "/v1/usage":
		s.handleUsage(w, r)
	case "/healthz":
		s.handleHealth(w, r)
	default:
		writeError(w, http.StatusNotFound, "not_found", "找不到该路径")
	}
```

⚠️ **保持既有 404 / 405 的文案与形状不变** —— 既有测试按文案断言。

`handleUsage`：

```go
// handleUsage 是 GET /v1/usage。
//
// ⚠️ **按令牌归集** —— 与网关记用量的口径完全一致(usageSubject)。
func (s *Server) handleUsage(w http.ResponseWriter, r *http.Request) {
	if s.usageQuerier == nil {
		writeError(w, http.StatusNotFound, "not_found", "找不到该路径")
		return
	}
	subject := usageSubject(r.Context(), r)
	sum, err := s.usageQuerier.SummaryBySubject(r.Context(), subject)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "网关内部错误")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"subject":   subject,
		"requests":  sum.Requests,
		"successes": sum.Successes,
		"failures":  sum.Failures,
		"images":    sum.Images,
	})
}
```

`handleHealth`：

```go
// handleHealth 是 GET /healthz。
func (s *Server) handleHealth(w http.ResponseWriter, r *http.Request) {
	if s.poolStats == nil {
		writeError(w, http.StatusNotFound, "not_found", "找不到该路径")
		return
	}
	st := s.poolStats()
	states := map[string]int{}
	for k, v := range st.States {
		states[string(k)] = v
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"states":     states,
		"queued":     st.Queued,
		"in_flight":  st.InFlight,
		"water_mark": st.WaterMark,
		"available":  st.Available,
		"dropped":    st.Dropped,
	})
}
```

- [ ] **Step 3: 换池 + 起后台循环**

`cmd/gptimg2/main.go` 的 `buildServer`：

```go
	// ② 账号池:内存热池(不查 DB、不用 DB 租约)。
	//
	// ⚠️ **热池实现了 gateway.AccountPool** —— 方法名与签名逐字相同,
	// 所以这里只是把传进去的实现换掉,网关包一行都不用改。
	hp := hotpool.New(poolStore, hotpool.Options{
		Now:               time.Now,
		Logger:            logger,
		Concurrency:       o.concurrency,
		ResidentRatio:     o.residentRatio,
		RefillInterval:    o.refillInterval,
		RefillBackoffMax:  o.refillBackoffMax,
		TokenRefreshBefore: o.tokenRefreshBefore,
		TokenTTLMargin:    o.tokenTTLMargin,
		ForbiddenThreshold: o.forbiddenThreshold,
		SuspectWindow:     o.suspectWindow,
		ChannelSize:       o.workerChannelSize,
		InspectorInterval: o.inspectorInterval,
		InspectorBatch:    o.inspectorBatch,
		RefreshTimeout:    o.refreshTimeout,
		RetireTimeout:     o.retireTimeout,
		QuotaTimeout:      o.quotaCheckTimeout,
		WatchdogInterval:  o.watchdogInterval,
		WatchdogTimeout:   o.watchdogTimeout,
		WatchdogRestartLimit: o.watchdogRestartLimit,
		Refresher:         authrefresh.NewRefresher(),
		Prober:            imgquota.NewProber(),
	})
```

⚠️ `gateway.NewScheduler(...)` **整段删掉** —— `pool.Loader` 与 `pool.ForbiddenPolicy` 在热池模型下不再参与取号。
⚠️ **但 `pool.ForbiddenPolicy` 的两个值（阈值 / 嫌疑窗口）要搬到 `hotpool.Options`** —— 状态机还是同一套。

`gateway.NewServer(hp, clientFactory, gateway.ServerOptions{... PoolStats: func() pool.PoolStats { return hp.Stats() } ...})`。

**先做启动复位**（在补货器启动**之前**）：

```go
// resetInUse 把遗留的 in_use 放回 fresh。
//
// ⚠️ **必须在补货器启动之前** ——
// 否则复位出来的号会和补货器捞到的号重复入队 ⇒ 同一个号同时被发出去两次。
//
// ⚠️ **为什么安全** —— 本节点的上一个进程已经死了,没有任何请求在跑;
// 多节点时每个节点一个独立池子、号不共享 ⇒ 复位自己的 in_use 不会踩到别的节点。
func resetInUse(ctx context.Context, st pool.Store) (int, error) {
	accs, err := st.ListInUse(ctx, 0) // limit=0 ⇒ 不限条数
	if err != nil {
		return 0, err
	}
	n := 0
	for _, acc := range accs {
		if err := st.SetStatus(ctx, acc.ID, pool.StatusFresh, time.Time{}, "startup_reset"); err != nil {
			return n, err
		}
		n++
	}
	return n, nil
}
```

`runServe` 里起四个循环，并在停机时按顺序收尾：

```go
	// ⚠️ **停机顺序要紧** ——
	// ① 先停「接受新请求」(HTTP server shutdown)
	// ② 再停补货器
	// ③ 再停 worker(等在飞的那一轮续期落库)
	// ④ 最后停巡查与看门狗
	//
	// ⚠️ **drain 必须 >= 单次续期的最长耗时** ——
	// 在飞的那一轮续期如果被截断,上游已经轮换了 refresh_token、
	// 新 token 落不了库 ⇒ 库里那份已作废 ⇒ 下一轮 invalid_grant ⇒ 号被判死。
	// ⇒ 单次续期超时 30s ⇒ drain 至少 60s。
```

⚠️ **默认 `-worker-drain` 从 30s 改成 60s**（gptrgtry 的默认值 30s 小于它自己的续期超时，是它自己注释里承认的风险）。

`cmd/gptimg2/worker.go`：
- **删掉** `pool.RefreshWorker` 与 `pool.ExpiryScanner` 的启动（被热池取代）；
- **保留** `pool.QuotaChecker`（额度巡检：给所有非 dead/banned/disabled 的号刷 `image_remaining`/`image_reset_at`，控制台的容量显示要用）。

- [ ] **Step 4: 跑测试 + 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./... -count=1 && go build ./... && go vet ./...
git add cmd/gptimg2 internal/gateway
git commit -m "feat(gateway): 换成内存热池,加 /v1/usage 与 /healthz 路由

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---
### Task 3.8 —— per-account HTTP client 缓存

**Files:**
- Create: `internal/hotpool/clientcache.go`
- Create: `internal/hotpool/clientcache_test.go`
- Modify: `internal/pool/imgquota/imgquota.go`（`NewClient` 改成接受一个 client 工厂）

**Interfaces:**
- Consumes: `internal/imgapi.New`、`internal/imgapi.Config`
- Produces:
  ```go
  // internal/hotpool/clientcache.go
  // ClientCache 按账号缓存生图客户端。
  type ClientCache struct { ... }
  func NewClientCache() *ClientCache
  // Get 取这个账号的客户端;没有就建一个。
  func (c *ClientCache) Get(acc pool.Account) (gateway.ImageClient, error)
  // Drop 丢掉这个账号的客户端(账号退场时调)。
  func (c *ClientCache) Drop(id int64)
  ```

- [ ] **Step 1: 写失败测试**

```go
func Test同一个号两次拿到同一个客户端(t *testing.T) {
	// 用一个假的 client 工厂,断言同一个账号 id 拿到的客户端是同一个指针。
}

func TestDrop之后拿到新客户端(t *testing.T) {
	// 断言 Drop 之后拿到的是另一个指针。
}
```

- [ ] **Step 2: 写实现**

```go
// ClientCache 按账号缓存生图客户端。
//
// ⚠️ **为什么必须缓存** ——
// cookie jar 是账号态,混用就是串号;uTLS 画像绑定模板,一个 client 一套 TLS 指纹,
// 中途不能换;代理绑定账号,混用会串出口。
// ⇒ 一个账号一个 client,连接跨请求复用(keep-alive)——
// 否则每次重做 TLS 握手,又慢又像机器人。
type ClientCache struct {
	mu      sync.Mutex
	clients map[int64]gateway.ImageClient
}
```

⚠️ **`internal/hotpool` import `internal/gateway`** ⇒ 依赖方向是 hotpool → gateway，而 gateway **不** import hotpool ⇒ **没有环** ✓（`pool.PoolStats` 放 pool 包就是为了避免 gateway → hotpool）。

⚠️ **hotpool 不要 import `internal/gateway`** —— 那会让热池依赖网关，依赖方向反了。
⇒ 在 hotpool 里**自己定义**接口（Go 的接口是结构化的，方法集一致就满足）：

```go
// ImageClient 是「能生图」的最小能力。
//
// ⚠️ **与 gateway.ImageClient 方法集相同** ——
// Go 的接口是结构化的 ⇒ gateway.ClientFactory 的函数值可以直接适配过来。
type ImageClient interface {
	Generate(ctx context.Context, opts imgapi.GenerateOptions) (*imgapi.Result, error)
}
```

⇒ 装配处（`cmd/gptimg2`）把 `hotpool.ImageClient` 的值转成 `gateway.ImageClient`（一个只做类型适配的闭包，不要复制第二份映射）。

- [ ] **Step 3: 在 `buildServer` 里接线**

`gateway.NewServer` 的 `clientFactory` 参数从 `gateway.NewImgapiClient` 改成：

```go
	clientFactory := func(acc pool.Account) (gateway.ImageClient, error) {
		return cache.Get(acc)
	}
```

⚠️ **退场时要 `cache.Drop(id)`** —— 否则 client 与指纹画像一直留在内存里。

- [ ] **Step 4: 跑测试 + 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/hotpool/... -count=1 -race && go build ./... && go vet ./...
git add internal/hotpool cmd/gptimg2
git commit -m "feat(hotpool): per-account HTTP client 缓存

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

### Task 4.1 —— `internal/web`：账号列表 + 池状态 + 容量

**Files:**
- Create: `internal/web/web.go`
- Create: `internal/web/api.go`
- Create: `internal/web/static/index.html`
- Create: `internal/web/web_test.go`

**Interfaces:**
- Consumes: `internal/pool.Store`、`internal/hotpool.Pool`、`internal/usage.Store`、`internal/token.Store`
- Produces:
  ```go
  package web

  // Options 是控制台的可调项。
  type Options struct {
      // Pool 是账号库。
      Pool pool.Store
      // HotPool 是热池(给水位与状态计数);nil ⇒ 那一段显示空。
      HotPool *hotpool.Pool
      // Usage 是用量库;nil ⇒ 用量接口 503。
      Usage usage.Store
      // Tokens 是令牌库;nil ⇒ apikey 管理接口 503。
      Tokens token.Store
      // AdminToken 是管理令牌;空 ⇒ 不鉴权(⚠️ 只允许本地调试用)。
      AdminToken string
      // Logger 是日志;nil ⇒ 丢弃。
      Logger *log.Logger
      // Now 是时钟;nil ⇒ time.Now。
      Now func() time.Time
  }

  // Handler 返回控制台的 http.Handler。
  func Handler(opts Options) (http.Handler, error)
  ```

- [ ] **Step 1: 写失败测试**

`internal/web/web_test.go`：

```go
package web

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"gptimg2/internal/pool"
	poolsqlite "gptimg2/internal/pool/sqlite"
)

// newStoreWithAccount 开一个内存库并塞一个可用账号。
func newStoreWithAccount(t *testing.T) (pool.Store, int64) {
	t.Helper()
	st, err := poolsqlite.Open(":memory:")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { st.Close() })
	id, err := st.InsertAccount(t.Context(), pool.Account{
		Email: "a@example.com", Status: pool.StatusFresh, FingerprintID: 1, DeviceID: "dev-a",
	})
	if err != nil {
		t.Fatal(err)
	}
	return st, id
}

// newHandlerWithStore 用给定的库造一个控制台 handler。
func newHandlerWithStore(t *testing.T, st pool.Store, adminToken string) http.Handler {
	t.Helper()
	h, err := Handler(Options{Pool: st, AdminToken: adminToken})
	if err != nil {
		t.Fatal(err)
	}
	return h
}

// newHandler 开一个带一个账号的控制台 handler。
func newHandler(t *testing.T, adminToken string) http.Handler {
	t.Helper()
	st, _ := newStoreWithAccount(t)
	return newHandlerWithStore(t, st, adminToken)
}

func Test账号列表需要管理令牌(t *testing.T) {
	h := newHandler(t, "adm-secret")
	req := httptest.NewRequest(http.MethodGet, "/api/accounts", nil)
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("码 = %d, 想要 401", rec.Code)
	}
}

func Test账号列表返回账号(t *testing.T) {
	h := newHandler(t, "adm-secret")
	req := httptest.NewRequest(http.MethodGet, "/api/accounts", nil)
	req.Header.Set("Authorization", "Bearer adm-secret")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("码 = %d, body = %s", rec.Code, rec.Body.String())
	}
	if !strings.Contains(rec.Body.String(), "a@example.com") {
		t.Fatalf("body 里没有邮箱: %s", rec.Body.String())
	}
}

func Test静态页可访问(t *testing.T) {
	h := newHandler(t, "adm-secret")
	req := httptest.NewRequest(http.MethodGet, "/", nil)
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("码 = %d", rec.Code)
	}
	if !strings.Contains(rec.Body.String(), "<html") {
		t.Fatalf("不是 HTML: %s", rec.Body.String())
	}
}
```

- [ ] **Step 2: 写实现**

`internal/web/web.go`：

```go
// Package web 是最小控制台。
//
// ⚠️ **静态页用 embed 打进二进制** —— 无前端构建、无 npm。
// ⚠️ **管理令牌与对外访问令牌是两回事** —— 泄了控制台令牌不等于泄了生图令牌。
package web

import (
	"embed"
	"errors"
	"io"
	"io/fs"
	"log"
	"net/http"
	"time"

	"gptimg2/internal/hotpool"
	"gptimg2/internal/pool"
	"gptimg2/internal/token"
	"gptimg2/internal/usage"
)

//go:embed static
var staticFS embed.FS

// Options 是控制台的可调项。
type Options struct {
	Pool    pool.Store
	HotPool *hotpool.Pool
	Usage   usage.Store
	Tokens  token.Store
	// AdminToken 是管理令牌;空 ⇒ 不鉴权(⚠️ 只允许本地调试用)。
	AdminToken string
	Logger     *log.Logger
	Now        func() time.Time
}

// Handler 返回控制台的 http.Handler。
func Handler(opts Options) (http.Handler, error) {
	if opts.Pool == nil {
		return nil, errors.New("控制台没有账号库")
	}
	if opts.Now == nil {
		opts.Now = time.Now
	}
	if opts.Logger == nil {
		opts.Logger = log.New(io.Discard, "", 0)
	}
	mux := http.NewServeMux()
	api := &api{opts: opts}
	mux.Handle("/api/", api.authed(api.routes))
	mux.Handle("/", staticHandler())
	return mux, nil
}

// staticHandler 返回静态页。
func staticHandler() http.Handler {
	sub, err := fs.Sub(staticFS, "static")
	if err != nil {
		return http.NotFoundHandler()
	}
	return http.FileServer(http.FS(sub))
}
```

`internal/web/api.go`（路由与鉴权）：

```go
package web

import (
	"encoding/json"
	"net/http"
	"strings"
)

// bearer 从 Authorization 头里取 Bearer 凭据。
//
// ⚠️ **大小写不敏感** —— RFC 7235 的 scheme 是大小写不敏感的。
func bearer(header string) (string, bool) {
	const prefix = "bearer "
	if len(header) <= len(prefix) || !strings.EqualFold(header[:len(prefix)], prefix) {
		return "", false
	}
	secret := strings.TrimSpace(header[len(prefix):])
	if secret == "" {
		return "", false
	}
	return secret, true
}

// writeJSON 写一个 JSON 响应。
func writeJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	// ⚠️ **编码失败只记一半** —— 头已经发出去了,只能到此为止。
	_ = json.NewEncoder(w).Encode(body)
}

// api 是控制台的 JSON 接口。
type api struct {
	opts Options
}

// authed 给一组处理器套上管理令牌鉴权。
func (a *api) authed(next map[string]http.HandlerFunc) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if a.opts.AdminToken != "" {
			secret, ok := bearer(r.Header.Get("Authorization"))
			if !ok || secret != a.opts.AdminToken {
				writeJSON(w, http.StatusUnauthorized, map[string]any{"error": "管理令牌无效"})
				return
			}
		}
		// ⚠️ **按路径的第一段分派** —— 简单够用,不必引路由库。
		parts := strings.Split(strings.TrimPrefix(r.URL.Path, "/api/"), "/")
		key := r.Method + " /api/" + parts[0]
		if len(parts) > 1 {
			key = r.Method + " /api/" + parts[0] + "/{id}"
		}
		h, ok := next[key]
		if !ok {
			writeJSON(w, http.StatusNotFound, map[string]any{"error": "没有这个接口"})
			return
		}
		h(w, r)
	})
}

// routes 是全部接口。
func (a *api) routes() map[string]http.HandlerFunc {
	return map[string]http.HandlerFunc{
		"GET /api/accounts":     a.listAccounts,
		"GET /api/pool":         a.poolStatus,
		"GET /api/capacity":     a.capacity,
		"GET /api/usage":        a.usage,
		"POST /api/accounts/{id}/disable": a.disableAccount,
		"POST /api/accounts/{id}/enable":  a.enableAccount,
		"POST /api/accounts/{id}/erase":   a.eraseAccount,
		"GET /api/keys":         a.listKeys,
		"POST /api/keys":        a.createKey,
		"POST /api/keys/{id}/revoke": a.revokeKey,
	}
}
```

`listAccounts`：

```go
// listAccounts 列账号。
//
// ⚠️ **不回显 token** —— 只给状态、额度、过期时刻、出口(脱敏)。
func (a *api) listAccounts(w http.ResponseWriter, r *http.Request) {
	accs, err := a.opts.Pool.ListAccounts(r.Context())
	if err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"error": "读账号库失败"})
		return
	}
	out := make([]map[string]any, 0, len(accs))
	for _, acc := range accs {
		out = append(out, accountView(acc))
	}
	writeJSON(w, http.StatusOK, map[string]any{"accounts": out})
}

// accountView 把账号变成对外视图。
//
// ⚠️ **token 一个字都不给** —— 控制台令牌泄露不等于让生图令牌泄露。
func accountView(acc pool.Account) map[string]any {
	return map[string]any{
		"id":              acc.ID,
		"email":           acc.Email,
		"status":          string(acc.Status),
		"status_until":    acc.StatusUntil,
		"image_remaining": acc.ImageRemaining,
		"image_reset_at":  acc.ImageResetAt,
		"used_count":      acc.UsedCount,
		"forbidden_count": acc.ForbiddenCount,
		"fingerprint_id":  acc.FingerprintID,
		"device_id":       acc.DeviceID,
		"proxy":           proxy.Redact(acc.ProxyURL),
		"access_expires_at": acc.AccessTokenExpiresAt,
		"refresh_expires_at": acc.RefreshTokenExpiresAt,
		"last_error":      acc.LastError,
	}
}
```

⚠️ `acc.ImageRemaining` 是 `*int` ⇒ JSON 里 `null` 表示未知（对应「上游没报数」）。

`poolStatus` / `capacity`：

```go
// poolStatus 返回池子状态。
func (a *api) poolStatus(w http.ResponseWriter, r *http.Request) {
	accs, err := a.opts.Pool.ListAccounts(r.Context())
	if err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"error": "读账号库失败"})
		return
	}
	states := map[string]int{}
	total := 0
	available := 0
	for _, acc := range accs {
		states[string(acc.Status)]++
		total++
		if acc.Status == pool.StatusFresh {
			available++
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"states":    states,
		"total":     total,
		"available": available,
	})
}
```

```go
// capacity 返回总生图容量。
func (a *api) capacity(w http.ResponseWriter, r *http.Request) {
	accs, err := a.opts.Pool.ListAccounts(r.Context())
	if err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"error": "读账号库失败"})
		return
	}
	remaining := 0
	known := 0
	for _, acc := range accs {
		if acc.ImageRemaining == nil {
			continue
		}
		known++
		remaining += *acc.ImageRemaining
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"image_remaining": remaining,
		"known_accounts":  known,
	})
}
```

`internal/web/static/index.html`：一个**不依赖任何构建**的原生 HTML + fetch 页面：

```html
<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>gptimg2 控制台</title>
<style>
 body { font: 14px/1.6 system-ui, sans-serif; margin: 24px; }
 table { border-collapse: collapse; width: 100%; }
 th, td { border: 1px solid #ddd; padding: 4px 8px; text-align: left; }
 th { background: #f5f5f5; }
 .row { margin: 12px 0; }
 input, button { padding: 4px 8px; }
</style>
</head>
<body>
<h1>gptimg2 控制台</h1>
<div class="row">
  <input id="token" type="password" placeholder="管理令牌">
  <button onclick="reload()">刷新</button>
</div>
<h2>账号池</h2>
<table id="accounts"><thead><tr>
<th>id</th><th>邮箱</th><th>状态</th><th>剩余额度</th><th>用次数</th><th>403 次数</th><th>出口</th><th>token 过期</th>
</tr></thead><tbody></tbody></table>
<h2>池状态</h2>
<pre id="pool"></pre>
<script>
const hdr = () => ({ "Authorization": "Bearer " + document.getElementById("token").value });
async function reload() {
  const a = await (await fetch("/api/accounts", { headers: hdr() })).json();
  const tb = document.querySelector("#accounts tbody");
  tb.innerHTML = "";
  (a.accounts || []).forEach(c => {
    const tr = document.createElement("tr");
    [c.id, c.email, c.status, c.image_remaining, c.used_count, c.forbidden_count, c.proxy, c.access_expires_at]
      .forEach(v => { const td = document.createElement("td"); td.textContent = v === null ? "?" : v; tr.appendChild(td); });
    tb.appendChild(tr);
  });
  const p = await (await fetch("/api/pool", { headers: hdr() })).json();
  document.getElementById("pool").textContent = JSON.stringify(p, null, 2);
}
reload();
</script>
</body>
</html>
```

- [ ] **Step 3: 跑测试 + 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/web/... -count=1 && go build ./... && go vet ./...
git add internal/web
git commit -m "feat(web): 最小控制台(账号列表 / 池状态 / 容量)

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 4.2 —— `internal/web`：账号操作（禁用 / 解禁 / 抹除）+ 加账号

**Files:**
- Create: `internal/web/accounts.go`
- Create: `internal/web/accounts_test.go`
- Modify: `internal/web/api.go`（接上三个处理器的实现）

**Interfaces:**
- Consumes: `internal/pool.Store`、`internal/hotpool.Pool`
- Produces:
  ```
  POST /api/accounts/{id}/disable
  POST /api/accounts/{id}/enable
  POST /api/accounts/{id}/erase
  ```
  ⚠️ **顺带加一个存储层方法**（抹除要删行）：
  ```go
  // pool.Store 新增
  //
  // DeleteAccount 删掉一行账号。
  //
  // ⚠️ **token 要先抹再删行** —— 删行失败时至少凭据已经废了。
  DeleteAccount(ctx context.Context, id int64) error
  ```
  ⇒ 加在 `internal/pool/store.go` + sqlite + postgres + `pooltest` 契约套件各一份。

- [ ] **Step 1: 写失败测试**

`internal/web/accounts_test.go`：

```go
package web

import (
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"gptimg2/internal/pool"
)

func Test使用中的账号禁止操作返回409(t *testing.T) {
	st, _ := newStoreWithAccount(t)
	if err := st.SetStatus(t.Context(), 1, pool.StatusInUse, time.Time{}, ""); err != nil {
		t.Fatal(err)
	}
	h := newHandlerWithStore(t, st, "adm-secret")
	req := httptest.NewRequest(http.MethodPost, "/api/accounts/1/disable", nil)
	req.Header.Set("Authorization", "Bearer adm-secret")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusConflict {
		t.Fatalf("码 = %d, 想要 409", rec.Code)
	}
}

func Test禁用不在池子里的账号成功(t *testing.T) {
	st, _ := newStoreWithAccount(t)
	h := newHandlerWithStore(t, st, "adm-secret")
	req := httptest.NewRequest(http.MethodPost, "/api/accounts/1/disable", nil)
	req.Header.Set("Authorization", "Bearer adm-secret")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("码 = %d, body = %s", rec.Code, rec.Body.String())
	}
	acc, _ := st.GetAccount(t.Context(), 1)
	if acc.Status != pool.StatusDisabled {
		t.Fatalf("状态 = %q, 想要 disabled", acc.Status)
	}
}
```

- [ ] **Step 2: 写实现**

`internal/web/accounts.go`：

```go
package web

import (
	"net/http"
	"strconv"
	"strings"
	"time"

	"gptimg2/internal/pool"
)

// disableAccount 禁用一个账号。
//
// ⚠️ **在用的一律拒绝(409)** ——
// 正在生图的号被禁用,等于让这次请求拿着一个已被判定不可用的账号继续跑。
func (a *api) disableAccount(w http.ResponseWriter, r *http.Request) {
	id, ok := a.accountID(w, r)
	if !ok {
		return
	}
	acc, err := a.opts.Pool.GetAccount(r.Context(), id)
	if err != nil {
		writeJSON(w, http.StatusNotFound, map[string]any{"error": "账号不存在"})
		return
	}
	if acc.Status == pool.StatusInUse {
		writeJSON(w, http.StatusConflict, map[string]any{"error": "账号正在被池子使用,不能操作"})
		return
	}
	if err := a.opts.Pool.SetStatus(r.Context(), id, pool.StatusDisabled, time.Time{}, "manual_disable"); err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"error": "落状态失败"})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"id": id, "status": string(pool.StatusDisabled)})
}

// enableAccount 解禁一个账号。
//
// ⚠️ **解禁 ≠ 直接回池** —— 它当初被封很可能是它的出口 IP 被牵连了;
// 直接回池,它绑着同一个出口,大概率再死一次。
// ⇒ v1 只把它落回 fresh(补货器会捞),**换出口留给人工重新导入**。
func (a *api) enableAccount(w http.ResponseWriter, r *http.Request) {
	id, ok := a.accountID(w, r)
	if !ok {
		return
	}
	acc, err := a.opts.Pool.GetAccount(r.Context(), id)
	if err != nil {
		writeJSON(w, http.StatusNotFound, map[string]any{"error": "账号不存在"})
		return
	}
	if acc.Status == pool.StatusInUse {
		writeJSON(w, http.StatusConflict, map[string]any{"error": "账号正在被池子使用,不能操作"})
		return
	}
	if err := a.opts.Pool.SetStatus(r.Context(), id, pool.StatusFresh, time.Time{}, "manual_enable"); err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"error": "落状态失败"})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"id": id, "status": string(pool.StatusFresh)})
}

// eraseAccount 抹掉一个账号(删行 + 抹 token)。
//
// ⚠️ **在用的一律拒绝(409)** —— 正在生图的号被抹掉,请求会拿着空凭据继续跑。
func (a *api) eraseAccount(w http.ResponseWriter, r *http.Request) {
	id, ok := a.accountID(w, r)
	if !ok {
		return
	}
	acc, err := a.opts.Pool.GetAccount(r.Context(), id)
	if err != nil {
		writeJSON(w, http.StatusNotFound, map[string]any{"error": "账号不存在"})
		return
	}
	if acc.Status == pool.StatusInUse {
		writeJSON(w, http.StatusConflict, map[string]any{"error": "账号正在被池子使用,不能操作"})
		return
	}
	// ⚠️ **先抹 token 再删行** —— 删行失败时至少凭据已经废了。
	if err := a.opts.Pool.SetTokens(r.Context(), id, "", ""); err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"error": "抹 token 失败"})
		return
	}
	if err := a.opts.Pool.DeleteAccount(r.Context(), id); err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"error": "删行失败"})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"id": id, "erased": true})
}

// accountID 从路径里取账号 id。
func (a *api) accountID(w http.ResponseWriter, r *http.Request) (int64, bool) {
	parts := strings.Split(strings.TrimPrefix(r.URL.Path, "/api/accounts/"), "/")
	if len(parts) < 2 {
		writeJSON(w, http.StatusBadRequest, map[string]any{"error": "路径不对"})
		return 0, false
	}
	id, err := strconv.ParseInt(parts[0], 10, 64)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"error": "账号 id 不是数字"})
		return 0, false
	}
	return id, true
}
```

⚠️ **`DeleteAccount` 是 `pool.Store` 里没有的方法** ⇒ 要在 Task 3.2 之后**补一个**（接口 + sqlite + postgres 各一份）。
⇒ 把它加进 Task 3.3 的改造里（`Store` 加 `DeleteAccount(ctx, id) error`），并补 `pooltest` 契约用例。

- [ ] **Step 3: 加账号（异步任务）**

`internal/web/api.go` 加：

```go
	"POST /api/accounts/add": a.addAccount,
```

`internal/web/addaccount.go`：

```go
package web

import (
	"context"
	"net/http"
	"sync"
	"time"

	"gptimg2/internal/importer"
	"gptimg2/internal/onboard"
)

// addTasks 是「加账号」的异步任务表。
type addTasks struct {
	mu sync.Mutex
	m  map[string]addTask
}

// addTask 是一个加账号任务的进度。
type addTask struct {
	ID      string    `json:"id"`
	Status  string    `json:"status"` // running | done | failed
	Total   int       `json:"total"`
	Imported int      `json:"imported"`
	Failed  int       `json:"failed"`
	Failures []onboard.Failure `json:"failures"`
	StartedAt time.Time `json:"started_at"`
	FinishedAt time.Time `json:"finished_at"`
}
```

⚠️ **加账号是长耗时**（登录 ~10~20s + MFA）⇒ 提交后立刻返回任务 id，页面轮询状态，**不能同步阻塞 HTTP 请求**。

- [ ] **Step 4: 跑测试 + 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/web/... ./internal/pool/... -count=1 && go build ./... && go vet ./...
git add internal/web internal/pool
git commit -m "feat(web): 账号操作(禁用/解禁/抹除,使用中返回 409)+ 异步加账号

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 4.3 —— `internal/web`：apikey 管理 + 用量视图

**Files:**
- Modify: `internal/web/api.go`
- Create: `internal/web/keys.go`
- Create: `internal/web/usage.go`
- Modify: `internal/web/static/index.html`（加两个区块）

**Interfaces:**
- Consumes: `internal/token.Store` / `internal/token.Service`、`internal/usage.Store`
- Produces:
  ```
  GET  /api/keys          列表(明文只显示一次)
  POST /api/keys          创建
  POST /api/keys/{id}/revoke  吊销
  GET  /api/usage         当天 / 7 天 / 30 天用量
  ```

- [ ] **Step 1: 写实现**

`internal/web/keys.go`：

```go
package web

import (
	"net/http"
	"strings"

	"gptimg2/internal/token"
)

// listKeys 列出对外访问令牌。
//
// ⚠️ **明文只显示一次** —— 库里只有哈希,这里列出来的也不含明文。
func (a *api) listKeys(w http.ResponseWriter, r *http.Request) {
	if a.opts.Tokens == nil {
		writeJSON(w, http.StatusServiceUnavailable, map[string]any{"error": "没有令牌库"})
		return
	}
	toks, err := a.opts.Tokens.List(r.Context())
	if err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"error": "读令牌库失败"})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"keys": toks})
}

// createKey 创建一个对外访问令牌。
//
// ⚠️ **明文只在这一次响应里出现** —— 之后库里只有哈希,谁也拿不回来。
func (a *api) createKey(w http.ResponseWriter, r *http.Request) {
	if a.opts.Tokens == nil {
		writeJSON(w, http.StatusServiceUnavailable, map[string]any{"error": "没有令牌库"})
		return
	}
	name := r.URL.Query().Get("name")
	if strings.TrimSpace(name) == "" {
		writeJSON(w, http.StatusBadRequest, map[string]any{"error": "缺 name"})
		return
	}
	created, err := a.opts.Tokens.Create(r.Context(), name)
	if err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"error": "创建令牌失败"})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"id": created.ID, "secret": created.Secret})
}

// revokeKey 吊销一个令牌。
func (a *api) revokeKey(w http.ResponseWriter, r *http.Request) {
	if a.opts.Tokens == nil {
		writeJSON(w, http.StatusServiceUnavailable, map[string]any{"error": "没有令牌库"})
		return
	}
	id := r.PathValue("id")
	if strings.TrimSpace(id) == "" {
		writeJSON(w, http.StatusBadRequest, map[string]any{"error": "缺令牌 id"})
		return
	}
	if err := a.opts.Tokens.Revoke(r.Context(), id); err != nil {
		writeJSON(w, http.StatusNotFound, map[string]any{"error": "令牌不存在"})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"id": id, "revoked": true})
}
```

⚠️ **`token.Store` 的方法名要照它实际的接口写** —— 动手前先读 `internal/token/` 的 `Store` 接口（`List` / `Create` / `Revoke` / `Resolve` 的名字与参数以那里为准）。

`internal/web/usage.go`：

```go
package web

import (
	"net/http"
	"time"

	"gptimg2/internal/usage"
)

// usageView 返回用量视图。
//
// ⚠️ **当天 / 7 天 / 30 天按「图片张数」算** —— 与网关记用量的口径一致。
func (a *api) usage(w http.ResponseWriter, r *http.Request) {
	if a.opts.Usage == nil {
		writeJSON(w, http.StatusServiceUnavailable, map[string]any{"error": "没有用量库"})
		return
	}
	subject := r.URL.Query().Get("subject")
	if subject == "" {
		writeJSON(w, http.StatusBadRequest, map[string]any{"error": "缺 subject"})
		return
	}
	now := a.opts.Now()
	since30 := now.Add(-30 * 24 * time.Hour)
	events, err := a.opts.Usage.Events(r.Context(), subject, since30, now)
	if err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"error": "读用量失败"})
		return
	}
	var d1, d7, d30 int
	cut1 := now.Add(-24 * time.Hour)
	cut7 := now.Add(-7 * 24 * time.Hour)
	for _, e := range events {
		d30 += e.Images
		if !e.At.Before(cut7) {
			d7 += e.Images
		}
		if !e.At.Before(cut1) {
			d1 += e.Images
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"subject": subject,
		"day1":    d1,
		"day7":    d7,
		"day30":   d30,
	})
}
```

- [ ] **Step 2: 跑测试 + 提交**

```bash
cd "D:/new-coding-workspace/gptimg2"
go test ./internal/web/... -count=1 && go build ./... && go vet ./...
git add internal/web
git commit -m "feat(web): apikey 管理与用量视图(当天 / 7 天 / 30 天)

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

## 四、验收

### 4.1 自动验收（每个任务都要过）

```bash
cd "D:/new-coding-workspace/gptimg2"
go build ./... && go vet ./... && go test ./... -count=1
```

⚠️ **一次都不许红**。红了先查是不是 `core.autocrlf` 造成的行尾问题（`git show :<file> | gofmt -d`），不要改测试迁就。

### 4.2 离线手工验收

```bash
cd "D:/new-coding-workspace/gptimg2"
# ① 配置能读
go run ./cmd/gptimg2 serve -config config/gateway.example.yaml 2>&1 | head -5
# ② 控制台能开
curl -s -H "Authorization: Bearer ${ADMIN_TOKEN}" http://127.0.0.1:8080/api/pool
# ③ 生图接口的路由在（用假令牌 ⇒ 期望 401）
curl -s -o /dev/null -w "%{http_code}\n" -X POST http://127.0.0.1:8080/v1/images/generations -d '{}'
# ④ 用量接口
curl -s -H "Authorization: Bearer ${ADMIN_TOKEN}" http://127.0.0.1:8080/v1/usage?subject=tok_x
```

### 4.3 真实账号验收（**必须人工** —— 消耗真实额度、要用真实凭据）

⚠️ **这一步 agent 绝不自己跑** —— 需要真实邮箱 / 密码 / TOTP / 代理。

| # | 步骤 | 期望 |
|---|---|---|
| 1 | `gptimg2 login -file 清单.txt` | 导入数 = 清单条数；库里每个号都有 token 与代理绑定 |
| 2 | `gptimg2 serve` 起服务，`curl /healthz` | `states.fresh >= 1`、`queued > 0` |
| 3 | `curl -X POST /v1/images/generations -d '{"prompt":"a red cube","n":1}'` | 200 + `data[0].b64_json` 非空 |
| 4 | 看控制台 | 刚用的号 `used_count` +1；额度 `image_remaining` 减 1 |
| 5 | 断网后重连 | 续期消费者把号续回来（`access_expires_at` 变新） |
| 6 | 手动把某号的 `status` 改成 `need_refresh` | 巡查在 5s 内把它续期并推回队列 |

⚠️ gptrgtry 的 `P2-7`「真实账号端到端验收」**至今是 human 卡** —— 这也是本项目最大的未实测项（规格 R6）。

---

## 五、自查（写完计划后对着规格过一遍）

### 5.1 规格覆盖

| 规格条目 | 落在哪个任务 |
|---|---|
| §1.1 搬包 + 改 import 路径 | T0.1 |
| §2 阶段 0 底座 | T0.1 T0.2 T0.3 |
| §2 阶段 1 代理库 | T1.1 |
| §2 阶段 2 账号入场 | T2.1 T2.2 T2.3 |
| §2 阶段 3 热池与生图闭环 | T3.1 … T3.7 |
| §2 阶段 4' 最小控制台 | T4.1 T4.2 T4.3 |
| §3 一号一 IP 一 指纹 | T1.1（身份前缀）· T2.2（注册域用同一模板）· T2.3（导入时绑定） |
| §4 代理库三层 + 有序多源 | T1.1 |
| §4.3 文件型只读不建库存表 | T1.1（文件源只是链上的一环，绑定落账号行由 `pool.Importer` 负责） |
| §5 账号入场（两种清单格式） | T2.1 T2.3 |
| §6.1 全景（`in_use` 语义） | T3.4 |
| §6.2 队列元素 = 快照 | T3.4 |
| §6.3 队列准入三关 | T3.4（`ListLoadable` + `tokenUsable`） |
| §6.4 补货器 + 退避 | T3.4 |
| §6.4.1 启动复位 `in_use → fresh` | T3.7（`runServe` 启动时先复位） |
| §6.5.1 单一通道 + 二次判定 | T3.5 |
| §6.5.2 归还分流表 | T3.4 T3.5 |
| §6.5.3 401 先落库后回队列 | T3.5 |
| §6.5.4 429 查额度 | T3.5 |
| §6.5.5 403 累计 + 阈值 | T3.5（`CountForbidden` + `ForbiddenThreshold`） |
| §6.5.6 worker 卡死（策略 c） | T3.6（看门狗） |
| §6.5.7 定期巡查三职责 | T3.6 |
| §6.6 通用队列库 | T3.1 |
| §6.7 per-account HTTP client 生命周期 | T3.8 |
| §6.8 账号入场与补号 | T2.3 |
| §6.9 退场三语义 | T3.4 T3.5 |
| §6.10 token 有效期与续期策略 | T3.2（列）· T3.5（续期）· T3.6（找待续期） |
| §6.11 在用状态可见 | T4.1（列表）· T4.2（409 拒绝） |
| §6.12 与 gptrgtry 差异 | T3.7（换池） |
| §7 网关对外（端点表） | T3.7（`/v1/usage` `/healthz`） |
| §7.3 对外错误码表 | T3.7（`errmap` 不变，429 的归因在热池侧改） |
| §8 后台 worker 拓扑 | T3.5 T3.6 T3.7 |
| §9 参考图上传 | **v1 不做**（规格已定） |
| §10 控制台 | T4.1 T4.2 T4.3 |
| §11 配置 | T0.3 |
| §12 测试策略 | 每个任务都带测试 |
| §13 风险 R1–R10 | 落在「四、验收」与各任务的 ⚠️ 注释里 |

### 5.2 覆盖缺口与补上的任务

规格 §6.7 要求「**client 跟着快照走**」：`imgapi.New()` 现在每次都新建 `bogdanfinn.NewStdClient()` ⇒ **每请求换一次 TLS 指纹与 cookie jar**。

⚠️ **这必须补一个任务**（编号 T3.8，放在 T3.7 之前）：

### 5.3 类型一致性自查

| 名字 | 定义处 | 用到的地方 |
|---|---|---|
| `pool.PoolStats` | T3.4（`internal/pool/stats.go`） | T3.4 `Pool.Stats` · T3.7 `/healthz` · T4.1 控制台 |
| `pool.Store.SetTokenExpiry` | T3.2 | T3.5 续期落库 · T3.3 `ListLoadable` |
| `pool.Store.ListLoadable` / `ListInUse` / `ListExpiringTokens` | T3.3 | T3.4 补货器 · T3.6 巡查 |
| `pool.Store.DeleteAccount` | T4.2（追加） | T4.2 抹除 |
| `hotpool.Options` | T3.4 | T3.5 T3.6 T3.7 |
| `hotpool.Pool.Acquire/Release` | T3.4 | T3.7 `gateway.NewServer` |
| `hotpool.Pool.RunWorkers/RunInspector/RunWatchdog` | T3.5 T3.6 | T3.7 `runServe` |
| `proxy.OrderedSource` / `proxy.FuncSource` | T1.1 | T2.3 `onboard` 的代理装配 |
| `importer.Parse` / `importer.Entry` | T2.1 | T2.3 `onboard.Run` |
| `onboard.Run` / `onboard.Options` | T2.3 | T2.3 CLI · T4.2 控制台加账号 |
| `config.Load` / `config.Config` | T0.3 | T3.7 `runServe` · T2.3 CLI |

### 5.4 遗留的开放问题（**实施时按这个判定，不必再问**）

| # | 问题 | 判定 |
|---|---|---|
| Q1 | `token.Store` 的方法名是什么？ | 实施 T4.3 时**先读 `internal/token/` 的接口**，按实际名字写，不猜。 |
| Q2 | `pool.Store.DeleteAccount` 要不要加？ | **要** —— 抹除功能需要它。加在 T4.2 里，同步补 sqlite / postgres / pooltest。 |
| Q3 | `usage.Store.Events` 的区间是闭区间吗？ | 是（gptrgtry 源码注释写明）。`day1` 的边界按「最近 24 小时」算，不是「自然日」—— 若要自然日，实施时改成 `now.Truncate(24h)` 的口径并在页面标注。 |
| Q4 | 补货器的退避怎么实现？ | `Pool.backoff` 原子量：补不到号就翻倍（上限 `RefillBackoffMax`），补上就复位。`refillInterval` 的定时器按当前退避时长睡。 |
| Q5 | 启动复位 `in_use → fresh` 在哪做？ | `runServe` 里、**补货器启动之前**：`store.SetStatus` 把所有 `in_use` 改成 `fresh`（用 `ListInUse` 拿清单）。 |
| Q6 | `used_count` 在什么时候 +1？ | **装载进队列时**（T3.4 `refill` 的事务里），对齐 gptrgtry `Scheduler` 的语义。 |
| Q7 | 429 的对外错误码要不要改？ | **不改** —— 对外仍是 429；改的是**账号的内部状态归因**（`cooldown` → 查额度后定）。 |
| Q8 | 多个子命令要不要共用一个配置？ | `serve` / `login` / `import` 都支持 `-config`；命令行开关**覆盖**配置文件（同 cliconf 的口径）。 |

---

## 六、给执行者的提醒

1. **搬过来的代码先让它绿** —— T0.1 的最后一步（`go test ./...` 全绿）是整个计划的地基，不要在它之前改任何逻辑。
2. **每个任务单独提交** —— 出问题好回滚，也让评审看得清。
3. **改动面要小** —— 「搬过来的文件保持原样」这条约束下，只有 T2.2 / T3.2 / T3.3 / T4.2 / T3.7 / T3.8 允许改搬过来的文件，且都是**加法**（加字段、加方法、加路由），**不改既有签名**。
4. **遇到规格没写的地方，按「五、遗留的开放问题」判定** —— 实施时不要停下来问，按那张表走；确实拿不准的，选**更保守**（宁可多留人工处理，也不要误判账号状态）。
5. **真账号验收不要自己跑** —— 消耗真实额度、需要真实凭据，是人工卡。
