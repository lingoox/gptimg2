# gptimg2 v1 —— 生图网关 + 多账号池自动续航（设计）

> 状态：**设计稿，待用户逐项确认**。
> 日期：2026-12-03
> 起点：`D:\lingoox_workspace\gptrgtry` 的 `worktree-feature+p2-imgapi-fingerprint-templates` 分支（比 master 多 471 个 commit）。

---

## 1. 背景

`gptrgtry` 已经把「纯协议注册 / 登录 / 生图」三件事跑通了，并且把生图核心（`internal/imgapi`）、账号池（`internal/pool`）、网关层（`internal/gateway`）、访问令牌（`internal/token`）、用量落库（`internal/usage`）全都写完并测绿。

⚠️ **更正（2026-12-04 复核）**：起笔时以为「没有可运行的网关入口」，那是因为看的 master 分支。
**worktree 分支上 `cmd/gateway` 是齐的**（801 行 main + import/token/usage/worker + 4000+ 行测试），
子命令有 `serve` / `import` / `token` / `usage`；`cmd/control`（控制面客户端）、`internal/control`、`internal/cliconf` 也都在。
⇒ **`cmd/gateway` 照抄不重写** —— v1 的改动只是**把装配时传进去的账号池实现换掉**（§6.12.1）。

真正缺的只有三块：

| 缺口 | 现状 | v1 要做的 |
|---|---|---|
| **账号入场** | `cmd/gateway import` 只吃**已经带 token 的 JSONL**；没有「邮箱+密码+TOTP 登录」这条路 | 新增 `gptimg2 login` 子命令（§5、§6.8） |
| **取号模型** | `pool.Scheduler` 每次取号查 DB + DB 租约 | 换成**内存热池**（§6） |
| **控制台** | 没有 Web 界面 | 新增 `internal/web`（§10） |

`gptimg2` 是一个**新仓库**：把这些已验证的库搬过来，补齐入口与编排，做成一个能长期跑的服务。

### 1.1 从 gptrgtry 搬什么

| 类别 | 包 | 规模 |
|---|---|---|
| **搬** | `browserfp` `fingerprint` `prooftoken` `turnstile` `so` `sentinel` `httpclient`(+`bogdanfinn`) `pkce` `totp` `auth` `proxy` `util` `imgapi` `pool`(+`sqlite`/`errmap`/`imgquota`/`authrefresh`) `token` `usage` `register` `mailbox`(+`mailclient`) | ≈ 43k 行（含测试） |
| **搬（含 `cmd/gateway`）** | `browserfp` `fingerprint` `prooftoken` `turnstile` `so` `sentinel` `httpclient`(+`bogdanfinn`) `pkce` `totp` `auth` `proxy` `util` `imgapi` `pool`(+`sqlite`/`postgres`/`errmap`/`imgquota`/`authrefresh`) `token` `usage` `register` `mailbox`(+`mailclient`) `pgdsn` `cliconf` `control`(+`agent`/`master`) `gateway` `cmd/gateway` `cmd/control` | ≈ 56k 行（含测试） |
| **不搬** | `cmd/regtest`（gptrgtry 自己的测试 CLI，与服务无关） | — |
| **新写** | `internal/queue`（通用队列库）`internal/worker`（worker 闭环框架）`internal/accountpool`（账号池）`internal/identity`（身份档案）`internal/proxy`（代理池）`internal/imagesize`（图片头解析）`internal/refimage`（参考图）`internal/imgjob`（生图编排）`internal/imgurl`（下载 URL 签名）`internal/app`（装配层）`internal/config` `internal/web`（控制台）`cmd/gptimg2`（单二进制 + 子命令，**从 `cmd/gateway` 改壳而来**） | 全新 |

> `register` + `mailbox` 这轮补进来 —— 注册流程需要邮箱验证码（`mailbox` 走第三方邮件服务）。

**搬运时的机械改动**（不涉及设计，只涉及文本）：

- 模块名 `gptrgtry` → `gptimg2`；所有 import 路径 `gptrgtry/internal/…` → `gptimg2/internal/…`；
- `go.mod` 重写：外部依赖保留 `github.com/bogdanfinn/fhttp`、`github.com/bogdanfinn/tls-client`、`github.com/google/uuid`、`github.com/pkoukk/tiktoken-go`（若无人用则去掉）、`modernc.org/sqlite`。
  ⚠️ **Postgres 依赖（`jackc/pgx`）照留** —— `cmd/gateway` 的 `openPoolStore` / `openTokenStore` / `openUsageStore` 三处都有「DSN 非空 ⇒ Postgres」的分支，删它要连带改 3000+ 行测试。
  **v1 默认走 SQLite**（DSN 留空 ⇒ SQLite 分支），Postgres 代码保留但开关不打开。
- 拷进来的文件保持**原样**，不重排、不重构 —— 搬进来的第一件事是「测试全绿」，不是「顺手改好」。

### 1.2 新仓库的一个白捡好处

新仓库从零 `git init`，**不继承 gptrgtry 那 6 个含真实凭据的历史提交**。
gptrgtry 里挂着的 `P0-8` / `X-1`「git 历史凭据残留」问题在这里直接消失（改密码仍建议做，但不影响新仓库）。

---

## 2. 范围

### 2.1 v1 包含

| 阶段 | 内容 |
|---|---|
| **0 · 底座** | 搬包（含 `cmd/gateway`）→ 新模块 → 改 import 路径 → **测试全绿**；`config/gateway.yaml` + 环境变量覆盖；`internal/config`；`internal/app` 装配层；`cmd/gptimg2` 改壳 |
| **1 · 代理库** | `internal/proxy` 扩成来源/分配/取用三层（`FuncProvider` 动态身份 + `FileAllocator` + resin/ipv6 **有序多源降级**） |
| **2 · 账号入场** | 清单解析（两种格式）→ 粘性出口 + 指纹固定 → **密码 + TOTP 登录** → 落库。**「一号一 IP 一 指纹」的契约在这一步立住** |
| **3 · 热池与生图闭环** | `internal/queue` 通用队列库 → 内存账号队列（快照）→ 补货器 → 续期/退场消费者 + 定期巡查 + 看门狗 → 网关换池（多图拆分 + usage）|
| **3' · 参考图 + 返回 URL** | `internal/imagesize`（只读文件头）→ `internal/refimage`（校验 / 落盘 / 上游三步 / 记账）→ `internal/imgjob`（拆 n · **先取 n 个号** · 并行 · 聚合）→ `internal/imgurl`（签**我们自己的**下载 URL）＋ 端点 `/v1/images/edits` 与 `/v1/files/{token}`。⚠️ **远程 `image_url` 也做**（代理拉取 + SSRF 防护，§9.6）＋ **缓存开关 + 凭会话 ID 找回这组图片**（`X-Gptimg2-Session-Id` + `GET /v1/sessions/{id}`，§9.8） |
| **4' · 最小控制台** | web：账号列表 / 池状态 / 容量 / apikey 管理 / 加账号 / 禁用·解禁·抹除 |

### 2.2 v1 不包含（但技术方案已探明，见 §9）

分布式控制面（P5）· **改图（mask 局部编辑）** · 可观测性指标 · 手机短信 · 账号健康探针 worker · IPv6 代理服务端

⚠️ **参考图上传（`/v1/images/edits`）v1 做** —— 技术方案见 §9，落地形态见核心库设计 §4.13。
⚠️ **远程 `image_url` v1 也做**（2026-12-04 改判）—— **走我们的代理拉取** + SSRF 防护（§9.6），
不是让上游去拉；拉回来后与上传件走**完全相同**的四道闸与上传链路。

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

`internal/proxy` **分两层**（v1 定稿）。

⚠️ **取用层整个取消**（O4 定）：gptrgtry 的取用层 `Pool` = **探活 + 出口 IP 去重 + 跨进程已用状态**，
这三样**我们全不要** ——
**出口可以共用**（D12）⇒「一号一未用出口」这个约束不存在 ⇒ 去重与跨进程状态都没意义；
**探活**的收益（提前发现坏代理）已被「逐行失败隔离」兜住（D11），代价却是每次分配多一次网络往返。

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
| 探不通的代理 | ⚠️ **v1 不探活**（O4）⇒ 坏代理只能等**登录失败**才被发现 ⇒ 它的失败被「逐行失败隔离」兜住（D11）。⚠️ **代价**：坏代理永远留在候选池，会被反复发给新账号 ⇒ 导入失败率 ≈ 代理池的脏率 ⇒ 运营自己清文件 |
| 控制台增删代理条目 | ❌ 不做 —— 文件不写回 |

**为什么不建库存表**：库存表唯一不可替代的价值是「控制台看得到代理池明细」—— 而我们**连代理明细页都不做**（O1②）⇒ 这条价值直接归零。不值得为它引入一张要跟文件同步状态的表。

**为什么不写回文件**：多进程并发写会把清单写坏；服务崩了可能留下半个文件；格式演进后老文件读不回来。状态落库则天然有事务和并发控制。文件只当「外部提供的候选清单」这一份输入。

### 4.4 纪律


- **必须走代理**：直连 `auth.openai.com` / `chatgpt.com` 必 403。
- **代理地址写错会静默直连** ⇒ 每次装配都要断言 `GetProxy() == 期望值`，否则「一号一身份（同号永远同出口）」的前提就破了而表面看着正常。
- **IPv6 出口也是出口**，风控不区分 v4/v6，一样会被批量停用。
- 出口 IP 在**拿到 token 的那一刻**就要记账，不能等整条流程跑完。

---

## 5. 账号入场

### 5.1 两种清单格式，都支持

```
# A. 分隔符格式（沿用 gptfree.txt 的写法）
email----password----totp_secret

# B. JSONL（可携带身份信息）
{"email":"...","password":"...","totp_secret":"..."}
{"email":"...","access_token":"...","refresh_token":"...","device_id":"...","fingerprint_id":7}
```

⚠️ **JSONL 可选字段**（O3② 定）：

| 字段 | 给了 | 没给 |
|---|---|---|
| `password` + `totp_secret` | 走**登录**流程拿 token | — |
| `access_token` + `refresh_token` | **直接落库**，不登录 | — |
| `device_id` + `fingerprint_id` | **复用这台设备**（注册产物复用 ⇒ 「注册那台设备 = 生图那台设备」） | 系统重新分配（轮询模板 + 新生成 device_id） |

⚠️ **两种记录可以混在同一个文件里**。
⚠️ **没给 `access_token` 也没给 `password`** ⇒ 这一行无意义 ⇒ 记为失败（分类：缺少凭据）。

### 5.2 入场流程（每个号串行）

详见 §6.8。摘要：

```
读清单 → 解析一行
  → 分配出口（多源有序：ipv6 → resin → file）
  → 分配指纹模板（轮询）+ 生成唯一 device_id（+ session_id）
  → 登录 auth.openai.com：密码 → TOTP MFA → access_token + refresh_token
  → 组装 pool.ImportRecord → pool.Importer.Import（一个事务）→ 落库为 fresh
  → 补货器下一轮把它捞进内存队列
失败只记这一行，不中断整批
```

**注册路径**（`register` + `mailbox`）产出同样的 `device_id` + 指纹模板 id，落进注册清单（manifest），后续导入时复用 —— 保证「注册那台设备」和「生图那台设备」是同一台。

### 5.3 三个必须写进注释的坑

1. **不能反复登录同一个号** —— 二次登录会吊销前一次 session 的 token。存活巡检只能走 refresh 探针。
2. **refresh token 每次使用都会轮换** —— 调用方必须用返回的新值覆盖旧值，丢了就等于账号死了。
3. **`device_id` 每号唯一**，模板可共用。

---

## 6. 账号池：内存热池 + SQLite 真源

> ⚠️ 本节是 v1 的**核心模型**，与 gptrgtry 现有的 `pool.Scheduler`（每次取号查 DB + DB 租约）**设计不同**。
> v1 采用**内存热池**：取号 = 出队，不查 DB；SQLite 是状态与凭据的**真源**，由补货器与 worker 异步维护。

### 6.1 全景

```
                     ┌──────────────────────────────────────┐
                     │   内存账号队列（热池）                 │
                     │   元素 = 账号快照(id/token/指纹/出口)    │
                     │   水位目标 = 并发 × 2~3               │
                     └──────────────────────────────────────┘
                        ▲ 补货(从 SQLite 读)      │ 出队=领用
                        │  ↓ 同时写 DB: fresh→in_use  ↓
   ┌────────────┐   定时器(1s)+事件触发    ┌──────────┐
   │  SQLite    │◀─────────────────────────│ 请求线程  │
   │  (真源)    │                          └──────────┘
   └────────────┘                                │
        ▲                    401/403/429/额度/5xx │ 成功 / 策略拒绝
        │ 状态落回（异步投递到 worker）             ▼
   ┌────────────────────────────────────────┐  归还队列
   │ worker 通道（channel 投递）              │  + 投递「写回 fresh」
   │  ├─ 续期消费者：401 → 刷新 token       │
   │  │        成功 → 更新快照 + 直接回队列    │
   │  │        失败 → dead（落库，永不回池）   │
   │  └─ 退场消费者：403/429/额度/5xx       │
   │           → 按状态机落状态，永不回队列     │
   └────────────────────────────────────────┘
```

⚠️ **「进队列」与「出队」不是一回事**：

| 时刻 | 内存 | SQLite |
|---|---|---|
| **加载进队列**（补货器） | 快照入队 | `fresh` → **`in_use`**（记「被本节点池子占着」） |
| **出队领用** | 快照出队 | 不变（还是 `in_use`） |
| **归还·成功 / 策略拒绝** | 快照回队列 | `in_use` → `fresh`（异步投递） |
| **归还·401** | 快照丢弃 | `in_use` → `need_refresh`（投递续期通道） |
| **归还·403** | 快照丢弃 | `in_use` → `suspect` / `banned`（投递状态通道） |
| **归还·429** | 快照丢弃 | **查额度后定**：额度=0 ⇒ `quota_exhausted`；额度正常 ⇒ **`fresh`**（投递状态通道，§6.5.4） |
| **归还·额度用完** | 快照丢弃 | `in_use` → `quota_exhausted`（投递状态通道） |

⇒ **SQLite 里的 `in_use` = 「这个号被本节点的池子占着」**（在队列里排队 或 正在生图，都算占着）
⇒ 控制台直接查 DB 就知道，**禁止一切写操作**。

⚠️ **状态机不用改** —— `pool.Account.Step` 已经支持全部迁移：
`TriggerLeased`(fresh→in_use) · `TriggerSuccess`/`TriggerContentPolicy`(in_use→fresh) ·
`TriggerUnauthorized`(→need_refresh) · `TriggerRateLimited`(→cooldown) ·
`TriggerForbidden`(→suspect/banned) · `TriggerQuotaExhausted`(→quota_exhausted) · `TriggerTransient`。
唯一要留意：`Transition.ReleaseLease` 标志在 hotpool 下**没有 DB 租约可释放** ⇒ **忽略它**（不写租约列）。

| 组件 | 职责 | 触发 |
|---|---|---|
| **内存账号队列** | 热池。**取号就是出队，不查 DB** | — |
| **补货器** | 队列水位不足 ⇒ 从 SQLite 读可用账号进队列 | 定时 1s + 事件（丢号时立刻触发一次） |
| **续期消费者** | token 快过期（<24h）/ 401 ⇒ 续期 | 事件（请求线程 401 + 巡查扫到）+ 单一 channel |
| **退场消费者** | 403 / 429 / 额度用完 / 5xx ⇒ 状态落回 SQLite | 事件（请求线程投递，不等） |
| **定期巡查** | 清孤儿 / 找待续期 / 到期回池 | 定时 5s，每轮 ≤5 条（§6.5.7） |

⚠️ **续期消费者要同时更新四处**：DB 的 access/refresh token + 两个过期时刻 · 队列快照的 token + 过期时刻。
⚠️ **写序：先落库，后回队列**（§6.5.3）。
⚠️ **refresh token 每次刷新都轮换** —— 旧值立刻失效，必须覆盖（见 §6.10）。

### 6.2 队列元素 = 账号快照（不是 id）

队列里放**账号快照**：

```go
type Snapshot struct {
    ID           int64
    Email        string
    AccessToken  string
    ExpiresAt    time.Time   // access_token 的过期时刻
    FingerprintID int
    DeviceID     string
    SessionID    string
    ProxyURL     string
    ProxyIdentity string
    UsedCount    int
}
```

**为什么不是 id**：取号时**必须能立刻判断 token 有没有效** —— 快照过期就发出去，上游回 401，白跑一趟还把好号误判成坏的。

⚠️ **快照会与 DB 脱节** ⇒ 三条纪律：

1. **出队时二次校验** `ExpiresAt` 剩余 > 阈值（默认 5 分钟）；不够 ⇒ **不发出去**，直接丢给续期消费者，队列换下一个。
2. **续期消费者就地更新快照**（token + 过期时刻），**写序：先落库、后回队列**（§6.5.3）。
3. **控制台的人工操作直接作用于队列**：禁用某个号 ⇒ **立即从队列摘除**（否则禁用形同虚设 —— 队列里的快照还会被领出去）。⇒ 泛型队列给 `RemoveIf(pred)`，**「按 id 摘除」由 `accountpool.Pool.RemoveAccount(id)` 包装**（`T` 没有 `ID` 字段，泛型队列没法直接提供 `RemoveByID`）。

### 6.3 队列准入（三关全过才能进）

| 关 | 条件 |
|---|---|
| 1 | `status == fresh` |
| 2 | `access_token` 剩余有效期 > 阈值（默认 5 分钟） |
| 3 | 未被人工禁用（`disabled` / `banned` / `dead` 一律不进） |

**这就是「热启动」**：启动时**不等续期**，先把 token 还没过期的号放进队列立刻能用；续期在后台慢慢做。

⚠️ **启动时不做批量验活**（不跑 refresh 探针预检）—— 启动要快。
代价：可能捞进一批**已被风控吊销**的号（准入检查只能挡「过期」，挡不住「被吊销」）。
它们会被领出去 → 401 → 投给续期消费者 → 续期失败 → `dead`。
**边用边死，换号重试接住** —— 这是有意识的取舍，不是遗漏。

### 6.4 补货器

```
水位不足（队列长度 < 并发 × 2~3）
  → 从 SQLite 读一批「可用且 token 未过期」的账号（status=fresh）
  → 逐个装配：指纹模板 + device_id + 出口代理 + per-account HTTP client
  → **写 DB：fresh → in_use**（Step(TriggerLeased)）
  → 推入队列
```

- **触发**：定时器（默认 1s）+ **事件**（账号被丢进 worker 时立刻触发一次）
- **水位 = 并发 × 2~3，只加载这么多** ⇒ 其余可用号留在 SQLite 里等下一轮。
  好处：内存有界、per-account client 数量有界（= 水位，不是账号池大小）。
- **队列空时的特例**：取号时若队列空 ⇒ **同步补一次货**（一次 SQLite 有界查询，毫秒级）⇒ 补上了就用，**仍空才 503**。
  ⇒ 既守住「没号可用就 503」的契约，又不让「一个号失败」把池子打穿。
- ⚠️ **补不到号时要退避**：DB 里没有合格号（都过期 / 都死 / 都 quota_exhausted）时，别每 1s 都去查一遍。
  建议指数退避（1s → 2s → 4s → … → 30s 封顶），一旦补上就复位。

#### 6.4.1 启动复位：把遗留的 `in_use` 放回 `fresh`

进程崩溃时，DB 里会留下一批 `in_use` 的号（正在生图时崩的）⇒ **它们永远卡在 `in_use`，再也不会被捞进队列**。

⇒ **启动时先把所有 `in_use` 复位为 `fresh`**（`Step(TriggerManualEnable)` 或直接 `SetStatus`）。

**为什么安全**：本节点的上一个进程已经死了，没有任何请求在跑；多节点时**每个节点一个独立池子、号不共享** ⇒ 复位自己的 `in_use` 不会踩到别的节点。

⚠️ **复位必须在补货器启动之前** —— 否则复位出来的号会和补货器捞到的号重复入队。

### 6.5 worker 通道（异步投递）

请求线程**只投递不等**（不等 SQLite 写锁），状态落库由 worker 异步完成。

#### 6.5.1 单一通道 + 单一消费者

**所有需要续期的来源投递到同一条 channel，由一个消费者处理**：

```
即时：请求线程 401 ──┐
                    ├──▶ channel ──▶ 单一续期消费者 ──▶ refresh
定期：巡查扫到待续期 ──┘
```

⇒ **同一个账号不可能被同时 refresh**。

⚠️ **为什么必须是单通道**：refresh token **每次使用都轮换，旧值立刻失效**。
两个 worker 同时 refresh 同一个号 ⇒ 一个成功、一个 `400 invalid_grant` ⇒ **「失败」的那个把号标成 `dead`** ⇒ 明明续期成功了，号却死了。**这是真 bug，不是理论风险。**

**消费时二次判定**（防重复投递 —— 巡查和即时可能把同一个 id 塞进 channel 两次）：

```
拿到 id → 重新读 DB →
  事件来源：强制续（刚被 401 打过，token 确实有问题）
  巡查来源：状态不是 need_refresh 且 token 也不快过期 ⇒ 跳过（已经有人续过了）
  否则 ⇒ 续期
```

⇒ 天然幂等，不需要额外的去重表。

#### 6.5.2 归还分流

| 结果 | 快照 | DB 状态 | 去哪 |
|---|---|---|---|
| 成功 | 回队列 | `in_use` → `fresh` | 投递「写回 fresh」 |
| 策略拒绝（正文文案） | 回队列 | `in_use` → `fresh` | 同上（**账号没问题**） |
| **401** | 丢弃 | `in_use` → `need_refresh` | **续期通道** |
| **403** | 丢弃 | `in_use` → `suspect` / `banned` | **状态通道** |
| **429** | 丢弃 | **查额度后定**（见下） | **状态通道** |
| 额度用完 | 丢弃 | `in_use` → `quota_exhausted` | **状态通道** |
| 5xx / 网络错 | 丢弃 | `in_use` → `fresh`（状态不变） | **状态通道**（只记 last_error） |

#### 6.5.3 401 的写序：**先落库，后回队列**

```
1. refresh 请求成功，拿到新 access_token + 新 refresh_token
2. ★立刻落库（同一事务：SetTokens + 两个过期时刻）
3. 再更新队列快照
4. 再回队列
```

⚠️ **第 2 步必须在 3/4 前面**：refresh token 每次用都轮换、旧值立刻失效。
⇒ 崩在「refresh 成功」和「落库」之间 ⇒ **新 token 丢了、旧 refresh token 已失效** ⇒ 这个号**救不回来**（只能重新登录，而重登会吊销该账号其它会话的 token）。
⇒ **先落库 ⇒ 崩了也还在库里**，启动复位后能捞回来。**这就是「防止服务突然宕机及时存档」的具体含义。**

#### 6.5.4 429：查额度后定状态

**每次 429 都查一次额度**（`conversation/init`，不消耗生图次数），然后：

| 查出来 | 状态 | 说明 |
|---|---|---|
| **额度 = 0** | `quota_exhausted`（`until = reset_at`） | 其实是额度用完，不是频率问题 |
| **额度 > 0** | **`fresh`（可使用）** | 号没问题，只是偶发限流 ⇒ 正常落库，**等取号器来取** |

⚠️ **「额度正常就放回可使用」不会造成死循环**：归还时 `used_count` 已在领用时 +1 ⇒ 它比别的号「用得多」⇒ 补货器按 `used_count` 升序捞 ⇒ **它排到后面去了**，不会立刻被再领。**轮换规则天然兜住。**

#### 6.5.5 403：累计 + 阈值

403 在我们这套协议里**基本就是账号侧问题**（策略拒绝是 200 + 正文文案，不是 403）⇒ 累计 `forbidden_count`，超阈值 → `banned`；未超 → `suspect`（30 分钟嫌疑窗口）。
⚠️ **`suspect` 到期回池时保留 `forbidden_count`**（跨窗口累计）—— 反复 403 的号最终会 `banned`。

#### 6.5.6 worker 卡死怎么办

**先分清两种「挂」**：

| 情形 | 后果 | 对策 |
|---|---|---|
| **panic** | Go 里 panic 直接杀整个进程 | ⇒ 不是「worker 挂」而是「服务挂」⇒ supervisor 重启 ⇒ **启动复位 `in_use → fresh`**（§6.4.1）⇒ 池子自动恢复 |
| **卡住**（上游 hang、DB 锁等） | 进程活着但 worker 循环不再消费 ⇒ 投递的账号全堆积 | ⚠️ **这才是真需要防的** |

**对策选 (c)：先就地重启循环，重启不了再退出。**

| # | 措施 | 说明 |
|---|---|---|
| 1 | **每个处理带 ctx 超时** | 续期 30s / 退场 10s / 查额度 15s ⇒ 单个任务卡不住循环 |
| 2 | **看门狗 (c)** | worker 每轮写心跳；看门狗每 10s 检查，**超 60s 没心跳 ⇒ 先尝试就地重启 worker 循环**；重启不了（连续 3 次失败）⇒ **打日志 + `os.Exit(1)`** 让 supervisor 拉起 |
| 3 | **channel 有界 + 背压** | 容量 1024；满了 ⇒ **丢弃 + 计数告警**，**绝不阻塞请求线程**（请求线程只投递，不等） |
| 4 | **孤儿号清理** | 丢弃/崩溃留下的孤儿，由定期巡查兜底（§6.5.7） |

#### 6.5.7 定期巡查 worker（5s / 5 条）

**周期 5s，每轮最多处理 5 条** —— 频率不高、只接触少量账号，不占 CPU。

| 职责 | 查什么 | 做什么 | 打上游？ |
|---|---|---|---|
| **① 清孤儿** | `status='in_use'` 且**不在「内存队列 id ∪ inFlight id」**里 | ★ 孤儿（worker 丢弃/崩溃留下的）⇒ 复位为 `fresh` | ❌ |
| **② 找待续期的** | `status='fresh'` 且 `access_token` 剩余 < 24h | 投递到续期通道 | ✅（refresh） |
| **③ 到期回池** | `status_until` 已到（cooldown / quota_exhausted / suspect） | 改回 `fresh` | ❌ |

⚠️ **①的比对集合必须是「queued ∪ inFlight」** —— 正在生图的号（inFlight）也不在队列里，只比 queued 会把它误判成孤儿。

⚠️ **② 为什么必需**：池子里**躺着的号（没被捞进队列的那些）没有任何事件源** —— 没被用过就不会 401 ⇒ 不主动续期的话，**10 天后它们的 token 集体过期**。
⇒ 某天队列里的号全被封了，补货器去捞它们 ⇒ **捞上来的是一批 token 全过期的死号** ⇒ 全 401 → 全 `dead`。
⇒ **没有定时扫描，池子会在 10 天后变成一个死号坟场**（而且是静默的）。
⇒ 这正是「access_token 在快过期的 24 小时内就刷新掉」这条规则的价值所在 —— **它不是给正在用的号续期用的，是给躺在 DB 里的号续命用的。**

#### 6.5.8 一致性提醒

⚠️ **策略拒绝（正文文案）不进任何 worker** —— 那是调用方的锅，不动账号，直接对外 400。
⚠️ **控制台会看到瞬时不一致**：请求线程投递到 worker 到 worker 落库之间有毫秒级延迟。
⚠️ **成功归还也是异步写** ⇒ 刚还回队列的号在 DB 里还短暂是 `in_use` ⇒ 控制台会显示它「使用中」、拒绝写操作。**这是有意的**（宁可暂时不可操作，也不要在 DB 里写出一个「看起来空闲、实际在队列里」的状态）。

### 6.6 通用队列库 `internal/queue`

**现在接进账号池了**（原计划「暂不接」已推翻 —— 内存热池模型必须要它）。

```go
package queue

type Queue[T any] struct{ ... }

func New[T any](cap int) *Queue[T]                          // cap<=0 = 无界
func (q *Queue[T]) Push(item T) bool                        // 有界且满 ⇒ false
func (q *Queue[T]) Pop() (T, bool)                          // 非阻塞
func (q *Queue[T]) PopWait(ctx) (T, error)                  // 阻塞：等元素 / ctx 取消 / 关闭
func (q *Queue[T]) PopIf(ctx, pred func(T) bool) (T, error) // 谓词取
func (q *Queue[T]) RemoveIf(pred func(T) bool) int          // 按谓词摘除（控制台禁用用；按 id 摘除由 accountpool 包装）
func (q *Queue[T]) UpdateIf(pred func(T) bool, fn func(*T)) int // 原地更新（续期后改快照的 token，位置不变）
func (q *Queue[T]) Len() int
func (q *Queue[T]) Cap() int
func (q *Queue[T]) Stats() Stats                            // Pushed/Popped/Dropped/Rejected 计数
func (q *Queue[T]) Close() error                             // 唤醒全部等待者
```

| 语义 | 决定 | 为什么 |
|---|---|---|
| 公平性 | 严格 FIFO，先来先到 | 不给号的人插队会饿死 |
| 谓词取不丢件 | 不满足的元素进 pending 暂存，取到目标后**按原序放回队头** | 跳过一个 token 过期的号不能把队列顺序搅乱 |
| 关闭语义 | `Close()` 后 `PopWait` 返回 `ErrClosed`；`Push` 返回 false | 服务停机时不能有一堆请求永久挂着 |
| 实现 | `mutex + sync.Cond`，**不用 channel** | 有界 + 谓词 + 关闭三件事用 channel 很难写干净 |
| 泛型 | `Queue[T any]`，不绑账号 | 账号池、代理池、任务队列都能用 |
| 原地更新 | `UpdateIf(pred, fn)` —— **只改字段，不动队列位置** | 续期后要改快照的 token；若「摘了再推」= 插队 ⇒ 破坏 FIFO 与轮换规则 |
| 满时 | `Push` **立即返回 false，不阻塞**；`Stats.Dropped` 计数 | 投递方是请求线程；丢弃必须**可观测**，否则账号会静默消失 |

⚠️ **`PopWait` 在 v1 里没有调用方**（池空就 503，不等号）—— 但它是库该有的语义，先写好、先测好，将来要用（等号模式）不用重写。

### 6.7 HTTP client 生命周期：**per-account，不做全局池**

| 理由 | 说明 |
|---|---|
| cookie jar 是账号态 | 混用就是串号 |
| uTLS 画像绑定模板 | 一个 client 一套 TLS 指纹，中途不能换 |
| 代理绑定账号 | 混用会串出口 |
| 数量天然有界 | 队列水位 = 并发 × 2~3 ⇒ 同时最多就这么多 client |

- 一个 client 同一时刻只服务一个请求（账号独占，由队列保证），但**连接跨请求复用**（keep-alive）—— 否则每次重做 TLS 握手，又慢又像机器人。
- **client 跟着快照走**：快照进队列时建 client；快照被丢进 worker 或从队列摘除时销 client。
  `imgapi.New()` 现在每次都新建 `bogdanfinn.NewStdClient()`，**必须加一层 per-account client 缓存**，否则等于每请求换指纹。

### 6.8 账号入场与补号

**触发源**：`gptimg2 import`（CLI 批量）· 控制台「加账号」（单个，异步任务）。
**v1 不做自动补号** —— 自动注册要消耗邮箱池，且注册出来的号寿命只有 13 分钟~6 小时，不能当产能来源。

```
清单一行 → 解析
  → 分配出口（多源有序：ipv6 → resin → file；动态源身份由 email 派生 ⇒ 同号永远同出口）
  → 分配指纹模板（轮询）+ 生成唯一 device_id（+ session_id）
  → 登录 auth.openai.com：密码 → TOTP MFA → access_token + refresh_token
  → 组装 ImportRecord → pool.Importer.Import（单事务）→ 落库为 fresh
  → 补货器下一轮把它捞进队列
```

- **幂等**：同 email 重复导入 ⇒ `ErrEmailExists` ⇒ **默认跳过**（不当失败）。「给死号换 token 复活」走**显式 `--reimport`**。
- **并发**：每个号的登录走各自出口，并发太高会同时撞风控 ⇒ **默认 2，可配到 4**。
- **失败隔离**：一行失败不影响整批；失败原因分类记录（登录失败 / MFA 失败 / 代理不可用 / 出口重复 / 邮箱已存在）。

### 6.9 退场的三种语义

| 类型 | 状态 | 回到队列？ | 需人工 | 资源处置 |
|---|---|---|---|---|
| **暂停（可自愈）** | `cooldown` / `quota_exhausted` / `suspect` | ❌（到期后由补货器重新捞） | ❌ | 资源全留 |
| **真退场（等人工）** | `dead`（续期失败）/ `banned`（403 超阈值） | ❌ 永不 | ✅ | 释放 client |
| **人工退场** | `disabled` | ❌ | ✅（人工解禁） | 释放 client · 立即从队列摘除 |
| **抹除** | 行删除 | — | ✅ | 物理删除 + 抹掉 token（仅凭据泄露时用） |

⚠️ **`banned` / `dead` / `disabled` 没有到期时间**，只能人工处理。

**退场时必须释放的资源**：

| 资源 | 处置 | 为什么 |
|---|---|---|
| per-account HTTP client | 销毁（关连接） | 否则连接与指纹画像泄漏在内存里 |
| 代理绑定字段 / 指纹模板绑定 | **保留**在账号行 | 审计用：死在哪条出口上要看得到 |
| 凭据 | 保留（审计） | 只在「抹除」时删 |

**人工解禁 `banned` 号不能直接回队列** —— 它当初被封很可能是**它的出口 IP 被牵连**了；直接回池，它绑着同一个出口，大概率再死一次。
⇒ 解禁 = **先 refresh 探针验证 + 允许换一条新出口**，再让补货器捞。

### 6.10 token 有效期与续期策略

**三个时间都要记**（新增两列）：

| 列 | 来源 | 用途 |
|---|---|---|
| `access_token_expires_at` | **签发时刻 + `expires_in`**（实测 864000 = 10 天） | 准入检查 + 续期触发 |
| `refresh_token_earliest_refresh_at` | refresh 响应的 `earliest_refresh_at`（= 服务端 now + 9 天） | 「最早能刷新的时刻」，用于判断该刷新了 |
| `refresh_token_expires_at` | **保守估算** = 签发时刻 + 10 天（与 access token 同量级） | refresh token 失效 ⇒ 只能重新登录（会吊销其它会话 token）⇒ 提前预警 |

⚠️ **access_token 虽是 JWT，但抓包记录的 claim 里没有 `exp`**（有过期时间的是 `id_token`，14 天）。
⇒ 过期时刻**必须靠 `expires_in` 算**，不能指望解 JWT。
**JWT 解析留着当兜底**：如果上游哪天在 claim 里加了 `exp`，优先用它；解不出就退回 `expires_in`。
⚠️ **JWT 只解码不验签** —— 我们没有签名密钥，也不需要（token 本身来自可信的登录/刷新响应，只读 `exp` 一个字段）。

**续期策略**：

| 规则 | 值 | 理由 |
|---|---|---|
| 提前续期 | **access_token 剩余 < 24h 就刷** | 用户实测别人的库这么做；也顺带保住 refresh token 的活性 |
| 准入余量 | token 剩余 > **5 分钟**才能进队列 / 才能发出 | 兜底（正常情况下 24h 前就刷了，队列里的 token 都很新） |
| refresh 失败 | → `dead` | refresh token 失效救不回来（只能重新登录，而重登会吊销其它会话） |

⚠️ **refresh token 每次使用都会轮换** —— 旧的**立刻失效**。
⇒ 续期成功后**必须用响应里的新值覆盖旧值**（access 和 refresh 两个都要），否则下一次续期直接 400 `refresh_token_invalidated`。
⇒ **续期成功后要同时更新 DB 的 token、队列快照的 token、以及两个过期时刻**，且**写序是「先落库、后回队列」**（§6.5.3）。

⚠️ **续期有两个触发源**：
- **即时**：请求线程收到 401（§6.5.1）；
- **定时**：巡查扫到「躺着没被用过的号」token 快过期（§6.5.7 职责②）。
⇒ **第二个源不能省** —— 池子里躺着的号没有 401 事件源，不主动刷就是**静默过期**。

⚠️ **放置超过 ~9 天的号，refresh token 会失效** ⇒ 只能重新登录（会吊销该账号其它会话的 token）。
⇒ 续期消费者的 24h 提前量同时也是「不让账号闲置」的机制。

### 6.11 在用状态可见（被池子占着的号）

**SQLite 的 `status = in_use` 就是「这个号被本节点的池子占着」** —— 在队列里排队、或正在生图，都算占着。

⇒ **控制台直接查 DB 就知道**，不需要读内存集合，也不需要额外的列。

| 位置 | 含义 | 谁改 |
|---|---|---|
| **DB `status=in_use`** | 被本节点池子占着 | 补货器加载进队列时写入；worker 落状态时改掉 |
| 内存 `queued` | 在队列里排队（内部用，区分「排着」与「在跑」） | 补货器入队 / 出队移除 |
| 内存 `inFlight` | 正在处理请求（内部用） | 出队加入 / 归还移除 |

**控制台账号列表** = DB 数据 + 两个内存标记（内部区分用，对外可以合并成「使用中」）：

| 标记 | 含义 |
|---|---|
| `in_use` | 被池子占着（DB 里 `status=in_use`） |
| `in_queue` / `in_flight` | 细分：在队列里排队 / 正在处理请求（进程内状态，只对本节点有效） |

**写操作的约束**（一律按 DB 的 `in_use` 判定）：

| 操作 | `in_use`（被占着） | 不在池子里 |
|---|---|---|
| 禁用 | ❌ **拒绝**（409 Conflict） | 落 DB `disabled` |
| 解禁 | ❌ 拒绝 | 落 DB `fresh`（补货器会捞） |
| 抹除 | ❌ **拒绝**（409） | 删行 + 抹 token |
| 重新导入（换 token） | ❌ **拒绝**（409） | 落 DB |

⚠️ **正在生图的号被禁用/抹掉，等于让这次请求拿着一个已被判定不可用的账号继续跑** ⇒ 一律拒绝。
⚠️ **「禁用一个在队列里排着的号」也被拒**（它在 DB 里就是 `in_use`）—— 这是有意的：
先让它用完这一轮归还，之后它就出队列了，再禁用。

---

### 6.12 与 gptrgtry 现有实现的差异

| 组件 | gptrgtry 现状 | v1 |
|---|---|---|
| 取号 | `pool.Scheduler.Acquire` → **每次查 DB** + DB 租约 | **内存队列出队**，不查 DB |
| 缓存 | `pool.Loader` 明确**不缓存**（怕状态陈旧） | **内存热池**，快照 + 出队校验 |
| `pool.Scheduler` / `pool.Loader` | 已测绿 | **v1 完全不用**（见 §6.12.1） |
| 「谁占着谁」 | DB 租约（`lease_token` + `lease_expires_at`） | **DB 的 `status=in_use`**（无租约列、无 TTL） |
| 状态落库 | 请求线程同步 `ReleaseLease` | **异步投递到 worker**；成功归还也异步写回 `fresh` |
| token 过期时刻 | DB 里没有 | 新增 `access_token_expires_at` / `refresh_token_earliest_refresh_at` / `refresh_token_expires_at` |
| 候选查询 | `ListCandidates(limit)`（只按 status 过滤） | 新增 `ListLoadable(limit)`：**fresh + token 未过期 + 按 `used_count` 升序** |
| 崩溃恢复 | 租约到期自动回收（`ReclaimExpiredLeases`） | **启动时把 `in_use` 复位为 `fresh`** |

#### 6.12.1 为什么 `pool.Scheduler` 彻底不用了

**部署前提**：**不存在多节点共用同一个号** —— 多节点时**每个节点有独立的账号池**（账号不跨节点共享，幂等由运营保证）。

⇒ **DB 租约要解决的问题（跨进程共享「谁占着谁」）根本不存在**。
⇒ `pool.Scheduler` / `pool.Store` 的 `AcquireLease` / `RenewLease` / `ReleaseLease` / `ReclaimExpiredLeases` 在 v1 **全部不接线**。
⇒ 代码**保留在仓库里不删**（已测绿的资产），但**不构造、不调用**。`pool.Store` 里租约那套原语留着不动，将来若真要跨节点共享账号池时直接用。

⚠️ **但 `gateway.AccountPool` 接口照旧满足** —— Go 的接口是结构化的，hotpool 与 Scheduler 的方法签名逐字相同：

```go
type AccountPool interface {
    Acquire(ctx context.Context, candidates []int64) (pool.Lease, error)
    Release(ctx context.Context, lease pool.Lease, trigger pool.Trigger, params pool.Params) (pool.Transition, error)
}
```

⇒ **v1 只是把装配时传进去的那个实现换掉**（`pool.NewScheduler(...)` → `hotpool.New(...)`），
**网关层 / 限流 / 白名单 / 令牌 / usage / 多图拆分 —— 一行都不用改**。

⚠️ `Acquire(ctx, candidates)` 的 `candidates` 参数在生产路径上**永远是 nil**（gateway 只有一处调用 `Acquire(ctx, nil)`）；hotpool 实现可忽略它。

⚠️ **2026-12-04 新增 `AcquireN`** —— 「先取 n 个号，后干活」（§7.4）：

```go
type AccountPool interface {
    Acquire(ctx context.Context, candidates []int64) (pool.Lease, error)
    // AcquireN 一次领用 n 个账号 —— **全有或全无**，不够就报错（不排队等待）。
    // 取号前先同步补一次货；错误里带「当前可用 M 个」。
    AcquireN(ctx context.Context, n int) ([]pool.Lease, error)
    Release(ctx context.Context, lease pool.Lease, trigger pool.Trigger, params pool.Params) (pool.Transition, error)
}
```

⚠️ **`AcquireN` 与 `Acquire` 的语义差别是刻意的** —— 单号取号是「取一个就用一个」；
`AcquireN` 是**全有或全无**，因为调用方的契约是「等全部完成、全成功才 200」。

⚠️ **`Acquire` 与 `AcquireN` 都不排队** —— 池空 ⇒ 同步补一次货 ⇒ 补不上就 503（带 `Retry-After`）。
**不排队等待**是刻意的：排队会把请求线程挂住，而生图本身可能就要一分钟。

#### 6.12.2 hotpool 独有的坑（v1 必须处理）

**坑 1 · 进程崩溃时，DB 里留下一批 `in_use` 的号**

崩溃瞬间正在生图的那几个号，DB 里是 `in_use` ⇒ 它们再也不会被捞进队列（补货器只捞 `fresh`）。

⇒ **启动时复位**：把所有 `in_use` 改回 `fresh`（见 §6.4.1）。
安全，因为本节点的上一个进程已经死了，没有任何请求在跑；多节点时每个节点池子独立、号不共享。

**坑 2 · 内存快照与 DB 脱节**

DB 里被禁用的号，队列里可能还有快照。
⇒ 但注意：**禁用操作被「`in_use` 拒绝」挡住了** —— 能被禁用的号一定不在队列里 ⇒ **不会出现「禁用了却还在队列里」的情况**。
⇒ 反向：DB 里被别的进程改的状态，队列不知道 ⇒ 出队时的 token 有效期校验是第一道防线，401 是第二道。

⚠️ **例外**：`internal/queue` 的 `RemoveIf` 仍要保留 —— 用于「解封 / 换出口 / 强制摘除」这类需要立刻把号从热池里拿走的操作。


## 7. 网关对外

### 7.1 端点

| 方法 | 路径 | 说明 | 现状 |
|---|---|---|---|
| POST | `/v1/images/generations` | OpenAI 兼容生图（`model`/`prompt`/`n`/`size`/`quality`/`response_format`） | ✅ 已有（`internal/gateway`），⚠️ **要改**：参数契约按 §7.3 的表重做，并**收 multipart**（`image` / `image_url`） |
| POST | `/v1/images/edits` | OpenAI 兼容改图（multipart，字段名 `image`） | ⚠️ **要新增**（2026-12-04）—— 参考图入口，见 §9 |
| GET | `/v1/files/{token}` | **我们自己签的**图片下载 URL（`response_format=url` 返回的就是它） | ⚠️ **要新增**（2026-12-04）—— §9.5 |
| GET | `/v1/sessions/{session_id}` | **凭会话 ID 找回这组图片**（`X-Gptimg2-Session-Id` 给的就是它） | ⚠️ **要新增**（2026-12-04）—— §9.8 |
| GET | `/v1/usage` | 按 token 查用量 | ⚠️ **要新增**（`UsageQuerier` 已存在，只是没挂路由）。口径见 §8.2 |
| GET | `/healthz` | 账号池状态：各状态计数、可用号数、总额度分布 | ⚠️ **要新增** |
| — | `/` (控制台) | 内嵌静态页，见 §10 | ⚠️ **要新增** |
| — | `/admin/*` | 控制台 JSON API（14 个端点，完整表见核心库设计 §8.4） | ⚠️ **要新增**。鉴权用 `ADMIN_TOKEN`，与 `/v1/*` 的 API Key **分开** |

⚠️ **`internal/gateway` 现在只有一个路由** —— 其它路径一律 404（`internal/gateway/server.go:147-157`）。
⇒ `/v1/usage` 与 `/healthz` 是**新增路由**，不是「已有但没实现」。

⚠️ **`/healthz` 的池状态用回调传进去**（`ServerOptions.PoolStats func() pool.PoolStats`）——
**不要让 `internal/gateway` import `internal/hotpool`**（那会把依赖方向倒过来）。
⇒ `PoolStats` 这个结构体定义在 `internal/pool` 里，两边都用它。

⚠️ **`/v1/files/{token}` 不用 API Key 鉴权** —— 它自己就是凭证（HMAC 签名 + 有效期）。
⇒ 调用方可以把 URL 直接丢给浏览器 / 别的机器下载。
⇒ 但**签名密钥必须只从环境变量来**（不进代码、不进日志、不进错误文本）。

### 7.2 行为

| 项 | 决定 |
|---|---|
| 返回 | 用 OpenAI 标准的 `response_format`：不传 / `b64_json` ⇒ 下载上游文件转 base64；`url` ⇒ **返我们自己签的下载 URL**（`/v1/files/{token}`，**不落盘**）。⚠️ **不是上游的 URL** —— 上游资产 URL **需要 Bearer 鉴权**，直接返等于返一个打不开的链接（§9.5） |
| 多图 | `n>1` → 拆 n 个单请求 → **先取 n 个号** → **并行**执行 → 聚合。`n` 上限**按形态区分**：b64 ≤ **4** / url ≤ **10**（§7.3） |
| 多图的部分失败 | **等全部完成**（不 fail-fast —— 请求已经发出去了，上游照跑）；**全部成功才 200**；有失败 ⇒ 返回第一个失败的错误码（对外仍是标准错误体，OpenAI 兼容不破）；⚠️ **已成功的那几张如实记 usage**（额度确实消耗了 ⇒ 账实相符） |
| **取号不足** | **先取 n 个号再干活** —— 取不到就 **503 + Retry-After**，**一个上游调用都没发生** ⇒ 不会出现「生成了 3 张、整体报错、额度白烧」（§7.4） |
| **缓存** | `url` 模式 ⇒ 上游的生成图**缓存**（保留 `files.retention`，**1h / 24h 可配**）；`b64_json` 模式 ⇒ **生成结束就删**（默认不入库，§9.8） |
| **会话 ID** | 响应头 `X-Gptimg2-Session-Id` 给出**我们自己的批次 ID** ⇒ 用户之后可 `GET /v1/sessions/{session_id}` 拿回这组图片（**API Key 必带 + 校验归属**）。⚠️ **不是上游的 `conversation_id`** —— n 个子请求分给 n 个账号 ⇒ n 个上游会话 ⇒ 上游任何一个都拿不回「这组」（§9.8） |
| 参考图 | `/v1/images/edits` 的 `image` 字段（multipart）**或** `image_url`（远程，**我们**经代理拉取，SSRF 防护 §9.6）；**合计 1–2 张**（上游 `prepare` 硬上限） |
| 鉴权 | Bearer 访问令牌；令牌不对 → **401** |
| 限流 | 令牌桶，按 token id 计桶；超限 → **429** + `Retry-After` |
| 白名单 | 来源 IP；不在 → **403** |
| 池空 | **503** + `Retry-After`：队列空 ⇒ **同步补一次货** ⇒ 补不上才 503（不排队等待） |
| 参数错 | **400** |
| 图太大 | **413**（单张 > 10 MiB） |

### 7.3 参数契约（**对外行为的唯一真相**）

⚠️ **不支持的参数一律 400，不静默忽略** —— 假装支持比报错更糟（调用方会以为遮罩生效了）。
⚠️ **`size` / `quality` / `image_url` 现在是「实现了」的，不是「忽略了」的**（2026-12-04 改判）：
三者各有明确语义（见下表 + §9.6），**不再回显 `X-Gptimg2-Ignored-Params`**。

| 参数 | 我们做什么 | 越界/不支持时 |
|---|---|---|
| `prompt` | 必填 | 空 ⇒ **400** |
| `model` | 接受 `gpt-image-1` / `gpt-image-2` / `auto` / 空 ⇒ 归一到 `gpt-image-2` | 其它 ⇒ **400**（拼错要暴露） |
| `n` | 按形态限：b64 ≤ 4 / url ≤ 10 | 越界 ⇒ **400** |
| `size` | **实现** —— 映射成上游的 `aspect_ratio`：`1024x1024`→`1:1`、`1536x1024`→`3:2`…（候选 `1:1`/`4:3`/`3:4`/`16:9`/`9:16`，**方向保留、取最接近的一个**，空 ⇒ 整个字段不发）。详见 §4.12.3.1 | 认不出的尺寸 ⇒ **400** |
| `quality` | **实现** —— **拼进提示词**做软实现（`请将图片质量设为 %s。`）；`auto` / 空 ⇒ 提示词不动。详见 §4.12.3.2 | 认不出的档位 ⇒ **400** |
| `response_format` | `b64_json`（默认）/ `url` | 其它 ⇒ **400** |
| `image`（edits） | 必填，**1–2 张** | 0 张 ⇒ **400**；>2 ⇒ **400** |
| `mask` / `stream` / `input_fidelity` / `background` / `output_format` / `output_compression` / `partial_images` | **不支持** | ⇒ **400** |
| `image_url`（远程引用） | **实现** —— **我们**用账号身份的代理把它拉回来 → 落盘 → 过四道闸 → 上游三步（§9.6）。**不是**让上游去拉 | 非 http(s) / 私有地址 / 拉不到 / 超时 ⇒ **400** |

⚠️ **`size` → `aspect_ratio` 的映射表**（上游没有 `size`，只有 `aspect_ratio`）：

| 我们收的 `size` | 发给上游的 `aspect_ratio` |
|---|---|
| `1024x1024` / 空 / `auto` | `1:1` |
| `1536x1024` | `4:3`（取最接近的候选） |
| `1024x1536` | `3:4` |
| `1792x1024` | `16:9` |
| `1024x1792` | `9:16` |

⚠️ **候选集里没有的 ⇒ 取绝对对数差最小的那个**，但**宽高方向必须保留**（横的不能映射成竖的）。

⚠️ **参考图的四道闸**（**我们比 chatgpt2api 强的地方** —— 它一个都没有）：

| 闸 | 值 | 越界时 |
|---|---|---|
| 单张大小 | ≤ **10 MiB** | ⇒ **413** |
| mime | ∈ {png, jpeg, webp}（**以文件头实测为准**） | ⇒ **400** |
| 宽 × 高 | 各 ≤ **4096 px** | ⇒ **400** |
| 数量 | ≤ **2** | ⇒ **400** |

### 7.4 取号不足怎么办（**先取号，后干活**）

```
① AcquireN(n) —— 一次要 n 个号，不够就报错（不排队等待）
   └─ 取号前先同步补一次货 ⇒ 补不上 ⇒ 503 + Retry-After
      错误里带「当前可用 M 个」⇒ 调用方知道该降 n 重试
② 拿到 n 个号 ⇒ 起 n 个 goroutine 并行干活
```

⚠️ **为什么不能「每个子请求各自取号」**：那样第 3 个子请求取不到号时，
前 2 个可能**已经生成了** ⇒ 额度白烧 + 整体报错 + 调用方一张拿不到。
⇒ **取号失败必须发生在任何上游调用之前。**

### 7.5 对外错误码表

| 情况 | 对外码 | 内部类别 | 账号动作 |
|---|---|---|---|
| 策略拒绝（正文文案） | 400 | `ErrContentPolicy` | **不动账号**（换号是错的） |
| 额度用完（正文文案） | 429 | `ErrQuotaExhausted` | → `quota_exhausted`，记 `reset_at` |
| 上游 429 | 429 | `ErrRateLimited` | → **查额度**后定：额度=0 ⇒ `quota_exhausted`；额度正常 ⇒ `fresh`（§6.5.4） |
| 上游 401 | 502 | `ErrUnauthorized` | → `need_refresh`，后台续期 |
| 上游 403 | 502 | `ErrForbidden` | → `suspect` +1，超阈值 → `banned` |
| 上游 5xx / 网络错 | 502 | transient | 换号，状态不变 |
| 令牌不对 | 401 | — | — |
| 白名单不过 | 403 | — | — |
| 限流超限 | 429 | — | — |
| 池空 / **取号不足** | 503 | — | — （⚠️ 取号不足时**一个上游调用都没发生**，§7.4） |
| 请求不合法 | 400 | — | — |
| **参考图太大（>10 MiB）** | **413** | — | — |
| **参考图数量/类型/像素不合规** | **400** | — | — |
| **不支持的参数（mask / stream / input_fidelity / background / output_format / output_compression / partial_images）** | **400** | — | — |
| **远程 `image_url` 拉不到 / 地址不合法** | **400** | — | — （拉取失败不算账号问题，§9.6） |
| **下载 URL 过期** | **410 Gone** | — | — （`/v1/files/{token}`，§9.5） |
| **下载 URL 签名不对** | **404** | — | — （**不与「不存在」区分**，避免探测） |
| **上游文件已删（下载时）** | **404** | — | — |

⚠️ **额度识别必须排在策略识别之前** —— 上游「额度用完」和「策略拒绝」都是 **HTTP 200 + 普通 assistant 消息**，靠文案区分。magpie 踩过：泛化短语（「不能生成」）会把额度耗尽误判成策略拒绝。

⚠️ **上游 `prepare` 返 400/422 ⇒ 对外 502**（不是 422）——
我们已经保证参考图 ≤2 张，所以上游 422 说明是**别的原因**（上游自己改了规则）⇒ 是上游异常，不是调用方的错。

---

## 8. 后台 worker（自动续航）

```
serve:
  打开 SQLite → 装配 内存队列 / 补货器 / gateway.Server / token.Service / usage.Store
    ├─ 补货器        每 1s + 事件     队列水位不足 ⇒ 从 SQLite 读可用账号进队列
    ├─ 续期消费者    单 goroutine      单一 channel ⇒ 同一账号不会被同时 refresh
    ├─ 退场消费者    单 goroutine      403/429/额度/5xx ⇒ 状态落回 SQLite
    ├─ 定期巡查      每 5s，每轮 ≤5 条 清孤儿 / 找待续期 / 到期回池
    ├─ 额度巡检      每 N 分钟         刷 image_gen 额度（不消耗次数）
    └─ 上游文件清理  每 1 分钟          删到期未删的上游资产 + 到期的上游会话（O6③/O13 定，§8.1）
                                          ＋ **封号账号的资源清空**（账号维度，§9.8 ②）
```

⚠️ **这些后台循环不是各自的代码，是同一条流水线上的几段**：续期/退场是**事件驱动**（被 401/403/429 触发），巡查/额度巡检/文件清理是**时间驱动**（扫库）。事件驱动与时间驱动会撞上同一个账号 ⇒ 靠 §6.5.1 的「消费时二次判定」去重。

### 8.1 上游文件的两个清理时机（O6③ + O9）

| `kind` | 是什么 | **什么时候删** | **谁删** |
|---|---|---|---|
| `uploaded` | **我们上传的参考图** | **同步到它之后立刻删**（⚠️ 不是「子请求结束就删」—— 删除要 `library_file_id`，只有同步才有 ⇒ §9.7.1） | 生图子请求里触发一次**按需同步** → 批量删（§9.7） |
| `generated` | ChatGPT 生成的图 | **`url` 模式 ⇒ 保留期到了**（`files.retention`，**1h / 24h 可配**）；**`b64_json` 模式 ⇒ 生成结束就删** | 上游文件清理 worker（每 1 分钟一轮） |

⚠️ **两者都记 `upstream_files` 账本** —— 账本是「还没删的上游资产」的真相：
清理 worker 靠它工作，**存储压力兜底**（逼近 500MB ⇒ 立刻清最老的）也靠它算。
⚠️ **删不掉也要记账**（`deleted_at` 留空）⇒ 压力兜底会再来一遍 ⇒ **不能静默丢**。
⚠️ **上传成功后立刻记账** —— 崩在「上传成功」与「记账」之间 ⇒ 这个文件永远不会被删 ⇒ 白占账号的云存储。
⚠️ **上游会话也删**（`DELETE /backend-api/conversation/id/{id}`）⇒ 会话历史不堆积（§9.7）。

⚠️ **删除是「两段式」（2026-12-04 实证）** —— 删除端点要 `library_file_id` / `parent_directory_id` / `file_name`，
这三个**只有清单接口能给** ⇒ **先同步清单、再批量删**（§9.7.1）：

| 阶段 | 动作 | 频率 | 失败时 |
|---|---|---|---|
| **同步** | `GET /backend-api/files/library/nodes`（cursor 分页）⇒ upsert 清单（补齐三个删除字段 + `file_size_bytes`） | 每账号每 10 分钟 | 跳过这轮，**账本不丢** |
| **删除** | 到期项 ⇒ `POST /backend-api/files/library/files/delete-batch`（批量） | 每分钟一轮 + 压力兜底 | **逐条判 `success`**；失败的 `deleted_at` 留空 ⇒ 下一轮再试 |

⚠️ **本地 `upstream_files.file_id` 存裸 id**（`file_…`，**不带 `sediment://`**）⇒ 与清单的 `file_id` 一一对应（§9.7.1）。
⚠️ **存储压力用上游给的 `file_size_bytes`** —— 比我们自己估的字节数准。

⚠️⚠️ **账本两态 + 记账时机**（这是「上传失败不会毁掉用户的图片资源」的关键）：

| 状态 | 含义 | 什么时候进这个状态 |
|---|---|---|
| `reserved` | **已拿到 `file_id`，字节还没传完** | **步 1（`POST /backend-api/files`）一返回 `file_id` 就立刻记账** |
| `ready` | 字节传完 | 步 3 成功 / 生图成功 |

⚠️ **封号 ⇒ 清空这个账号的所有资源**（**账号维度**，§9.8 ②）：
账号进 `banned` ⇒ 清理 worker 查 `account_id = ? AND deleted_at IS NULL` ⇒ 同步清单 ⇒ 批量删。
⇒ 不然这些资源**永远占着那个废号的 500MB**。

⇒ ⚠️⚠️ **上游会话的删除时机跟着缓存走**（2026-12-04 改判）：
**缓存期内不删会话**（会话还在，才能「凭会话 ID 找回这组图片」，§9.8）⇒ **到期才删会话**；
**b64 模式（不缓存）⇒ 生成结束就删会话**（不留痕迹）。
⚠️ **删会话是否连带删附件未实测**（U11）⇒ **逐文件删仍要做**（文件可能不在会话里）。

⇒ **记账必须提前到「拿到 `file_id` 的那一刻」** ——
步 1 之后上游那边**文件对象已经存在、已经占配额**了；
崩在步 2（传字节，可能传很久）⇒ 我们手里已有 `file_id` ⇒ 能删。
⇒ **晚记 ⇒ 那个文件永远找不到、永远删不掉** ⇒ 白占账号的 500MB ⇒ 账号迟早生不了图。

### 8.2 用量口径（O8 定）

**记录粒度 = 子请求**，一次 HTTP 调用产生 n 条（n 个子请求各一条），共用一个 `request_id`：

```sql
CREATE TABLE IF NOT EXISTS usage_records (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id TEXT    NOT NULL,     -- 一次调用的 id（UUID）⇒ n 个子请求共用
    token_id   INTEGER NOT NULL,     -- 调用方（哪个 API Key）
    account_id INTEGER NOT NULL,     -- 用掉的账号
    images     INTEGER NOT NULL DEFAULT 0,   -- 这个子请求生成几张（0 或 1）
    ok         INTEGER NOT NULL,              -- 0/1
    error_kind TEXT,                          -- 失败时的类别（诊断用）
    created_at TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_token_time   ON usage_records(token_id, created_at);
CREATE INDEX IF NOT EXISTS idx_usage_account_time ON usage_records(account_id, created_at);
```

| 口径 | 算法 | 用途 |
|---|---|---|
| **调用数** | `COUNT(DISTINCT request_id)` | 今天被调用了几次 |
| **成功图数** | `SUM(images)` | **账单口径**（图确实生成了，额度确实消耗了） |
| **失败数** | `COUNT(*) - SUM(ok)` | **健康度口径**（成功率） |

⚠️ **⚠️ 账实相符 ≠ 账实相等**：一次 n=5 的调用只成功 3 张 ⇒ 调用方收到错误、**拿不到图**，但我们记 **3 张成功** —— 额度确实消耗了 3 张。
⚠️ **账号维度也记** ⇒ `SUM(images) GROUP BY account_id` ⇒ 哪个号贡献了多少产能、哪个号在拖后腿。

`GET /v1/usage` 返回（**非 OpenAI 标准端点**，格式自定）：

```json
{
  "requests": 120,
  "images": 115,
  "failed": 5,
  "period": { "day": 10, "week": 63, "month": 240 },
  "by_account": [ {"account_id": 42, "images": 30} ]
}
```

**续航链路（401）**：请求遇 401 → 号投给续期消费者 → refresh 成功 ⇒ **先落库（§6.5.3）** → 更新快照 → 直接回队列；失败 ⇒ `dead`（落库，永不回池）。

**续航链路（429）**：→ 退场消费者 → **查额度** → 额度为 0 ⇒ `quota_exhausted`（记 `reset_at`）；额度正常 ⇒ **`fresh`，正常落库，等取号器来取**（§6.5.4）。

**续航链路（额度用尽）**：→ `quota_exhausted`（记 `reset_at`）→ 巡查的「到期回池」改回 `fresh` → 补货器按准入条件捞进队列。
⚠️ 额度巡检**只对 fresh 的号下架**，但会**给所有非 dead/banned/disabled 的号刷额度**（写 `image_remaining`/`image_reset_at`）。

**额度不写死**：free 套餐实测 5~25 张/天（不是一个定值），一律按 `conversation/init` 读到的 `remaining` / `reset_after` 算。

⚠️ **到期回池改的是 DB 状态，不是「送号回队列」** —— 改完之后由**补货器**按准入条件捞进队列。v1 里「回池」只有两条路：补货器捞、续期消费者直接放回。

**看门狗**：每个 worker 循环每轮写心跳；看门狗每 10s 检查，超 60s 无心跳 ⇒ **先就地重启循环**，连续 3 次失败 ⇒ `os.Exit(1)` 交给 supervisor（§6.5.6）。

---

## 9. 参考图上传 + 返回形态（**v1 做**）

> ⚠️ **2026-12-04 改**：这一节原先是「v1 不做，方案已探明」。
> 现在**参考图上传 v1 做**（O9），`url` 模式也改成**返我们自己签的 URL**（O6），
> **远程 `image_url` 也做**（走我们的代理 + SSRF 防护，§9.6）。
> 落地形态（包名 / 函数签名 / 使用示例）见核心库设计 **§4.12 ~ §4.14**。

### 9.1 上游不是 multipart，是三步

| 步 | 端点 | 内容 |
|---|---|---|
| 1 | `POST /backend-api/files` | JSON：`file_name` / `file_size` / `use_case:"multimodal"` / `width` / `height` → `{file_id, upload_url}` |
| 2 | `PUT upload_url` | **裸字节**；头 `X-Ms-Blob-Type: BlockBlob`、`X-Ms-Version: 2020-04-08`、`Content-Type: <实测 mime>`、`Origin/Referer: https://chatgpt.com`、`User-Agent: <模板 UA>` |
| 3 | `POST /backend-api/files/{file_id}/uploaded` | body `{}` |

⚠️ **步 1 的 body 只有五个字段**（`file_name` / `file_size` / `use_case` / `width` / `height`）
—— **不要多发** `mime_type` / `store_in_library` / `library_persistence_mode`（未经实证的字段）。
⚠️ **步 2 必须用同一个客户端**（同一代理 + 同一指纹）—— 中途换身份就是「同一次上传用了两台设备」。

⚠️⚠️ **拿到 `file_id`（步 1 返回）就立刻记账**，不要等三步走完 —— 见 §8.1 的「账本两态」。
**每条失败路径上，上游都不会留下「我们找不到的文件」**：

| 失败点 | 上游有没有这个文件 | 我们的账本 | 谁来清 |
|---|---|---|---|
| 步 1 失败（拿不到 `file_id`） | **没有** | 无记录 | 不用清 |
| 步 2 失败（字节没传完） | **有**（空的/半截的） | `state='reserved'` | 清理 worker（同步后删） |
| 步 3 失败（字节传完没标记完成） | 有 | `state='reserved'` | 同上 |
| 生图失败（上传成功） | 有（完整） | `state='ready'` | 同上 |
| 成功 | 有 | `state='ready'` | 保留期到了删 |

⚠️ **步 2 失败 ⇒ 用同一个 `upload_url` 重传**（Put Blob 覆盖同一个 blob ⇒ 幂等）⇒ 传完再走步 3。
⚠️ **步 2/3 都失败 ⇒ 那个文件可能压根不在 library 清单里**（上游没登记）⇒ 清单删不到它
⇒ 记为风险 **U10**（§13）。缓解：重传；再失败就**记账 + 告警**，等上游自己回收。

**引用**：用户消息 `content_type:"multimodal_text"`，
parts = `{"content_type":"image_asset_pointer","asset_pointer":"sediment://{file_id}","width":…,"height":…,"size_bytes":…}` + 文本
（**图片在前，提示词在后**）；另带 `metadata.attachments[]`
（`id` / `name` / `size` / `width` / `height` / `mime_type` / `source:"local"`）
⇒ 上游 `prepare` 从这里收 `attachment_mime_types`（排序去重）与 `prepare_image_upload_ids`。

⚠️ **`asset_pointer` 用 `sediment://`** —— 上游抓包实证是这个前缀；
`file-service://` 只在解析侧被认过（**发送侧未实证**）⇒ 用实证过的那个。

### 9.2 四个硬约束

1. `prepare` 请求体要带 `attachment_mime_types`（排序去重）和 `prepare_image_upload_ids`，后者**最多 2 个**，≥3 直接 **422** ⇒ **一次最多 2 张参考图**。
2. 步 2 是单次 `Put Blob`（非分块），**必须先知道 `file_size`** ⇒ 步 1 的 JSON 里就要填**精确字节数** ⇒ **参考图必须落临时文件**（不能只留内存）。
3. **`file_id` 是账号态** —— **同账号跨请求可以复用，不同账号不可用** ⇒ n 个子请求分给 n 个账号 ⇒ **每个账号各上传一遍 ⇒ n×m 次上传**。
4. **`file_id` 的复用性不等于「可以省一次上传」** —— 跨账号用不了，所以省不掉。

⚠️ **第 3 条的容量账**：n×m 次上传 ⇒ 3×n×m 次上游 HTTP 调用。
n=10、m=2 ⇒ 60 次调用 + 10 次生图。**这是 n 必须有上限的原因之一**（另一条是响应体）。

### 9.3 pipe 方案（省内存）

```
客户端 multipart → 网关落临时文件（拿到精确长度）→ 步1 声明长度 → 步2 从文件流式 PUT → 删临时文件
```

内存占用与图片大小无关；代价是磁盘 IO + 上传失败不能原地重试（字节已流走，需要重传文件）。

⚠️ **临时文件在 `data/uploads/<request_id>/` 下，必须在 `.gitignore` 里** ——
里面是**凭据相邻物**（用户上传的图片）。
⚠️ **进程崩了会留下孤儿** ⇒ 启动时清一遍 `data/uploads/`（mtime > 1h 的）。
⚠️ **本地文件在整个 HTTP 请求生命周期内存在**（子请求并发读同一批文件，**只读** ⇒ 安全），
请求结束（成功 / 失败 / **客户端单方面关闭连接**）就删 ——
**客户端断开也算这次请求「完成」**，不保留、不等重试。

### 9.4 没有编辑专用模型

改图和生图都是 `system_hints:["picture_v2"]` + `model:"auto"`（`gpt-image-2` 在上游就是 `auto`），
区别只在用户消息带不带 `image_asset_pointer`。

⚠️ **上游没有 `mask` 概念** ⇒ mask 只能是「本地把遮罩烧进源图再上传」⇒ **v1 不做，400**。

### 9.5 返回形态：`url` 模式返**我们自己的** URL

⚠️ **上游资产 URL 需要鉴权** —— 上游抓包实证：

> `GET /backend-api/files/download/{file_id}?download_intent=false&inline=true&conversation_id={id}`
> 返回 JSON 含 `download_url`，指向 `https://chatgpt.com/backend-api/estuary/content?...`，
> **且需要 Bearer Token 才能访问**。

⇒ **上游没有任何免鉴权的图片 URL** ⇒ 「把上游 URL 直接返给调用方」= 返一个**打不开**的链接。

⇒ **我们的方案（O6 定稿，B 案）**：返**我们自己签的 URL** ——
`https://host/v1/files/{token}`（HMAC-SHA256 签名，**无状态**，1h 有效）。
调用方来取时，我们**用账号的身份**去上游下载（两跳）再回字节 ⇒ **不落盘**。

```
GET /v1/files/{token}
  ① 验签 + 查有效期（过期 ⇒ 410；签名不对 ⇒ 404）
  ② 查这个账号，取**当前有效**的 access_token（签发后可能已经刷新过）
  ③ 用该账号的身份造客户端（同一代理 + 同一指纹）
  ④ 两跳下载上游文件（第一跳拿 download_url，第二跳拿字节）
  ⑤ 原样回字节
```

⚠️ **URL 有效期（`files.url_ttl`，默认 1h）必须 ≤ 上游文件保留期（`files.retention`，1h / 24h 可配）**
⇒ 调用方什么时候来取都拿得到 ⇒ 配置校验强制这条。
⚠️ **`/v1/files/{token}` 不用 API Key 鉴权** —— 签名本身就是凭证。
⚠️ **签名密钥只从环境变量来**（不进代码、不进日志、不进错误文本）。

### 9.6 远程 `image_url`：**我们**代理拉取 + SSRF 防护

让我们的网关去拉**调用方给的任意 URL** 是**教科书级 SSRF**：
可以打内网 `10.x` / `172.16.x` / `192.168.x`、环回、云元数据接口 `169.254.169.254`。

⚠️ **v1 做远程 `image_url`**（2026-12-04 改判）—— 但**不是**让上游去拉，而是**我们**去拉，
且**必须**带防护（否则风险就是上面那一串）：

| 防护 | 做法 |
|---|---|
| 协议白名单 | 只允许 `http` / `https` |
| **走我们的代理** | 用**账号身份的那个代理**去拉（与上游同一出口 ⇒ 不暴露我们的机房 IP） |
| 私网地址拒绝 | 解析出的 IP 落在 私有 / 环回 / 链路本地 / 组播 / 保留段 ⇒ 拒 |
| **禁跟随重定向** | 不自动跟 301/302 ⇒ 避免「先给个公网地址、再跳到内网」 |
| 大小上限 | 响应体 ≤ 参考图上限（10 MiB）⇒ 超出即断 |
| 超时 | 单次拉取有超时（默认 15s） |
| 数量 | 远程图与上传件**合计 ≤ 2 张**（上游硬上限） |

⚠️ **残余风险：DNS rebinding** —— DNS 是**代理侧**解析的，我们做的是「解析后判 IP」；
若解析与实际连接之间发生重绑定，**判定的 IP 与实际连到的 IP 可能不同**。
⇒ 缓解：**禁跟随重定向** + 限响应大小 + 走第三方出口代理（不在我们机房网段）。
⇒ **未完全消除**，记进 §13 的 **U8**。

拉回来的字节**落临时文件** ⇒ 走**和上传件完全相同的四道闸**（§7.3）⇒ 再走上游三步（§9.1）。
⇒ **远程图与上传件在下游完全同构** —— 后面所有逻辑不用分叉。

### 9.7 删除（v1 需要，O6③ 定）

ChatGPT 每个账号的云存储只有 **500MB**，占用的既有用户上传的图、也有 ChatGPT 生成的图
⇒ **必须及时删**，否则账号的存储被占满 ⇒ 后续生图直接失败（而且是「号看着还活着但生不了图」这种最难查的故障）。

**保留期分两种**：

| kind | 是什么 | 保留期 | 理由 |
|---|---|---|---|
| `uploaded` | 我们上传的参考图 | **同步到它之后立刻删**（⚠️ 不是「子请求结束即删」—— 删除要 `library_file_id`，只有同步才有 ⇒ §9.7.1） | 参考图是中间产物；它是我们**放进去**的，最该早点清 |
| `generated` | ChatGPT 生成的图 | **2 小时**（`upstream_retention`） | 交付物 —— 签名 URL 有效期 1h，必须保证 URL 有效期内文件还在 |

⚠️ **存储压力兜底**：某账号未删字节逼近 **500MB**（阈值 `400MiB` = 419430400 字节）⇒ **不等保留期**，立刻清最老的。
⚠️ **字节数用上游清单给的 `file_size_bytes`** —— 不用我们自己估的（大小口径见 §9.7.1）。

⚠️ **上游会话也删**（⚠️ **2026-12-04 改判：删除时机跟着缓存走**）：
- **`url` 模式（缓存）** ⇒ **缓存期内不删会话** ⇒ **保留期到了才删**
  （会话还在，才能「凭会话 ID 找回这组图片」，§9.8）；
- **`b64_json` 模式（不缓存）** ⇒ **生成结束就删会话**（不留痕迹）。

⇒ 会话历史不会无限堆积（⚠️ chatgpt2api **只在文本路径删**，图片路径不删 ⇒ 它的账号会话在堆积）。
⚠️ **删会话是否连带删附件未实测**（U11）⇒ **逐文件删仍要做**（文件可能不在会话里）。

#### 9.7.1 上游云存储的清单与删除（**实证**，2026-12-04）

⚠️ **删除端点需要清单接口才有的字段** ⇒ 设计成**两段式**：**先同步清单、再批量删**。

**段一 · 同步清单**：`GET /backend-api/files/library/nodes`

> query：`entry_surface=library` / `include_hidden_files=false` / `include_files=true` /
> `include_saved_entities=true` / `defer_sharing_badges=true` / `include_sites=false` /
> `include_folder_counts=false` / `include_onedrive=false` / `hydrate_folder_thumbnails=true`

⇒ 返回：

```
{"items":[{"id":"libfile_…","file_id":"file_…","name":…,"parent_directory_id":"libdir_…",
           "mime_type":…,"file_size_bytes":…,"state":"ready",
           "thumbnail_url":…,"origination_message_id":…,"origination_thread_id":…,
           "expires_at":null,"trashed_at":null}],
 "cursor":"library-nodes:v1:…"}
```

⇒ ⚠️ **cursor 分页**（带 `cursor` 继续拉）⇒ **页数上限 10**（防跑飞）。
⇒ 逐条 upsert 进 `upstream_files`，**补齐** `library_file_id` / `parent_directory_id` / `file_name` / `mime_type` / `bytes`。
⇒ ⚠️ **`trashed_at != null` 的条目要跳过** —— 它已经进回收站了，对着它发删除没有意义。

**大小口径（`file_size_bytes` 是唯一的真相）**：

| 场景 | 大小从哪来 |
|---|---|
| **存储压力兜底** | **该账号清单里所有未删项的 `file_size_bytes` 之和** |
| **同步之后**账本里的 `bytes` | **覆盖成 `file_size_bytes`** |
| **同步之前**（刚上传/刚生成） | 先填**我们自己送的字节数**（上传时声明的 `file_size`）⇒ 同步后被上游的值覆盖 |

⚠️ **两路不一致时以 `file_size_bytes` 为准** —— 它才是上游**实际占**的量。
⚠️ **单位是字节，不要再换算** ⇒ 直接用整数；阈值配置写 `400MiB` ⇒ 代码里 `419430400`。

**段二 · 批量删除**：`POST /backend-api/files/library/files/delete-batch`

⚠️ **必须先同步才有这三件套** ⇒ **删除路径统一成**：「**同步（定期 or 按需）→ 拿三字段 → 批量删**」。
⇒ **按需同步**：要删的时候当场触发一次该账号的同步（只读、成本低）⇒ 子请求结束即可删。
⇒ **同步带 1 分钟缓存**（同一账号 1 分钟内不重复翻页）⇒ 批量请求不会把清单接口打爆。

> body：`{"files":[{"library_file_id":…,"file_id":…,"parent_directory_id":…,"file_name":…}]}`

⇒ 返回：`{"success":true,"files":[{"library_file_id":…,"success":true,"status_code":200}]}`
⇒ ⚠️ **批量里可能部分失败** ⇒ **逐条判 `success`** ⇒ 失败的 `deleted_at` 留空 ⇒ 下一轮再试。
⇒ ⚠️ **不能把整批当成功** —— 整批当成功 = 那些真没删掉的永久泄漏在账号云存储里。

⚠️ **本地 `upstream_files.file_id` 存裸 id**（`file_00000000489481f59634f4ea595bb667`，**不带 `sediment://`**）
—— 正好对上清单里的 `file_id` ⇒ **本地存的指针与上游云存储库的 `file_id` 一一对应**；
⇒ 找到了指针，就能**拉起**（下载）也能**删掉**。
⇒ **引用时**才拼成 `sediment://{file_id}` 发给上游。

⚠️ **两段式的代价**：段一失败 ⇒ 这轮拿不到 `library_file_id` ⇒ **删不掉**（但**账本不丢**）
⇒ 所以「同步失败」≠「文件泄漏」—— 账本还在，压力兜底会再来一遍。

### 9.8 缓存开关 + **凭会话 ID 找回这组图片**（2026-12-04 新增）

> **需求原文**：返回结果时**在响应头把这次生成的会话 ID 带上**；
> 用户之后**凭会话 ID 还能拿回这组图片**（图片缓存 1 小时或 24 小时）。
> 并且**加一个字段配置是否缓存**，**只有在 `response_format=url` 的时候生效**，
> 否则（b64）**生成结束就删**，可能都不入 DB。

#### ① 对外的「会话 ID」= **我们自己的批次 ID**（不是上游的 `conversation_id`）

⚠️⚠️ **n 个子请求分给 n 个账号** ⇒ 每个子请求有自己的上游 `conversation_id`
⇒ **上游那 n 个 ID 里任何一个都只对应 1 张图，拿不回「这组」**。

⇒ 对外发**一个批次 ID**：

```
响应头  X-Gptimg2-Session-Id: <session_id>
响应体  { "session_id": "…", "data": [ … ] }
```

⚠️ **必须加 `Access-Control-Expose-Headers: X-Gptimg2-Session-Id`** ——
否则浏览器端 JS **读不到**这个响应头 ⇒ 这个功能对 Web 调用方等于没有。

#### ② ⚠️ **不建独立的会话表** —— 一张 `upstream_files` 覆盖三个维度

**会话 = 「`session_id` 相同的那一组行」** ⇒ 会话的元数据**从那 n 行聚合出来**：

| 想要的 | 怎么从一张表得到 |
|---|---|
| 会话存在吗 | `SELECT … WHERE session_id = ? LIMIT 1` |
| 这组有哪几张图 | `WHERE session_id = ? AND image_type='download' AND deleted_at IS NULL` |
| 会话的创建时间 | `MIN(created_at)` |
| 会话的到期时间 | `MIN(expires_at)` |
| 会话归属哪个 key | 任一行的 `api_key_id`（n 行同一个值） |
| 会话有几张图 | `COUNT(*)` |

⇒ **三个维度 ⇒ 三列 ⇒ 三个索引**（表结构见核心库设计 §4.13.5，**唯一真相**）：

| 维度 | 列 | 索引 | 典型用途 |
|---|---|---|---|
| **账号** | `account_id` | `idx_uf_account` | **封号 ⇒ 清空这个号的所有资源**；存储压力统计 |
| **会话** | `session_id` | `idx_uf_session` | **查某次会话返回了哪些图**（找回） |
| **缓存时间** | `expires_at` | `idx_uf_live` | **查该删的**（`expires_at <= now AND deleted_at IS NULL`） |
| 归属 | `api_key_id` | `idx_uf_key` | 会话找回时校验「这个会话属于你」 |

⚠️ **`api_key_id` 是「不建会话表」的代价** ——
没有独立的会话表 ⇒ **归属信息只能落在每一行上**（n 行重复同一个整数，代价可忽略）。
⇒ **不要省这一列** —— 省了就是越权：任何持有有效 key 的人，拿别人的 `session_id` 就能取图。

⚠️ **`expires_at` 取代「created_at + 配置里的 retention」** ——
保留期可能被改，而**行上的到期时刻是固定的** ⇒ 改配置只影响**之后**新建的行。

#### ③ 找回端点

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

⚠️ **重新签 URL，不重新下载上游** ⇒ 找回 = 一次 DB 查询 + 一次 HMAC ⇒ 很便宜。
⚠️ **会话剩余寿命 < `url_ttl`** ⇒ 用**剩余寿命**当 ttl ⇒ 不会签出「必然 404」的链接。
⚠️ **顺序：归属 → 过期** —— 归属不符一律 404 ⇒ 不会泄露「这个 session 存在过」。

#### ④ 缓存开关

| `files.cache_mode` | `url` 模式 | `b64_json` 模式 |
|---|---|---|
| `"url"`（默认） | **缓存**（`expires_at = created_at + retention`）⇒ 签的 URL 有效 | **不缓存** ⇒ `expires_at = created_at`（生成完就删） |
| `"all"` | 缓存 | **也缓存** ⇒ 也能用会话 ID 找回（重新签 URL） |

⚠️⚠️ **不提供 `"none"`** —— **url 模式不能不缓存**：
不缓存 ⇒ 我们签的 URL 立刻失效 ⇒ **等于给调用方一个打不开的链接** ⇒ 契约破了。
⇒ 所以「是否缓存」这个开关的落点是 **b64 模式要不要也缓存**。

⚠️ **b64 模式「不入 DB」只能是「`session_id` 留空 + `expires_at = created_at`」**，不是「完全不记」——
**删除要 `library_file_id`，不记账就删不掉** ⇒ 文件会一直占着账号的 500MB。
（除非上游的 `DELETE /conversation/id/{id}` 连带删附件 —— **待实测 U11**。）

⚠️ **b64 且不缓存 ⇒ 响应头不给 `X-Gptimg2-Session-Id`** ——
没有可找回的东西，给一个查不到的头只会让调用方困惑。

#### ⑤ TTL 与配置

| 配置 | 默认 | 含义 |
|---|---|---|
| `files.url_ttl` | `1h` | 签名 URL 的有效期 |
| `files.retention` | `24h` | **上游文件的保留期（缓存期）**，**1h / 24h 可配** |
| `files.cache_mode` | `"url"` | 缓存开关（见 ④） |

⇒ 强制 **`retention ≥ url_ttl`**。
⇒ ⚠️ **会话的到期时间不单独配** —— 它 = 各行的 `expires_at`（同一批次一样）
⇒ **少一个配置项、少一处可能配歪的地方**。

## 10. 控制台（最小版）

**形态**：Go `embed` 把静态页打进二进制，JSON API 驱动，**无前端构建、无 npm**。管理接口用访问令牌鉴权。

⚠️ **完整端点表（14 个）在核心库设计文档 §8.4** —— 这里只列页面。
⚠️ **加账号与解禁都是长耗时 ⇒ 异步任务**（提交返回 task id，页面轮询 `GET /admin/tasks/{id}`）。
⚠️ **加账号表单里的「出口身份」是只读回显**，不是输入项 —— identity 由 email 派生（§4.1），手填会破坏「同号永远同出口」。

**页面**：

| 页面 | 内容 |
|---|---|
| 账号池 | 表格：邮箱 / 状态（可用·冷却·额度用尽·待续期·隔离·封禁·死）/ 剩余额度 / 重置时间 / 出口 IP / 指纹模板 / token 剩余有效期 / 最近错误 |
| 账号操作 | 禁用 / **解禁（先 refresh 探针验证 + 可换出口，再回池）** / 抹除（删行 + 抹 token）/ 重新导入换 token ⚠️ **使用中的号一律拒绝（409）** |
| 容量 | 总生图容量（各账号 `remaining` 之和）、当天 / 7 天 / 30 天生图量。⚠️ **必须同时显示「额度采集时间」** —— 额度是定时巡检来的（默认 120 分钟），不是实时的 |
| 加账号 | 表单：邮箱 / 密码 / TOTP / 出口身份 → 后台跑登录流程 → 异步回填结果 |
| API Key | 创建（明文只显示一次）/ 列表 / 吊销 / 用量。⚠️ **只做速率限流，不做总额度**（O7 定）⇒ key 带 `name` / `created_at` / `disabled` / 每 key 的速率配置 |
| 健康 | **内存队列水位（当前 / 目标）**、各状态计数、可用号数、worker 最近一轮结果 |

**加账号是长耗时**（登录 ~10~20s + MFA）⇒ 提交后立刻返回任务 id，页面轮询状态，不能同步阻塞 HTTP 请求。

---

## 11. 配置

`config/gateway.yaml` + 环境变量覆盖（`${ENV}` 引用敏感项）：

```yaml
server:   { port: 8080, public_base: "" }
storage:  { sqlite: "./data/gptimg2.db", pressure_threshold: "400MiB" }   # ⚠️ 不落盘 ⇒ 没有 images_dir
                                                    # ⚠️ upstream_retention 已并入 files.retention（§9.8 ④）
uploads:                                                       # 参考图（2026-12-04 新增）
  dir:      "./data/uploads"          # 临时目录；⚠️ 必须在 .gitignore 里
  max_bytes: "10MiB"                 # 单张上限 ⇒ 超过 ⇒ 413
  max_edge: 4096                     # 宽/高各不超过这个 ⇒ 超过 ⇒ 400
  max_count: 2                       # 一次最多几张 ⇒ 超过 ⇒ 400（上游 prepare 硬上限也是 2）
  types:    ["image/png", "image/jpeg", "image/webp"]   # ⚠️ 以文件头实测为准，不信调用方说的
  remote:                             # 远程 image_url（2026-12-04 新增）
    enabled:  true
    timeout:  "15s"                  # 单次拉取超时
    max_bytes: "10MiB"               # 响应体上限 ⇒ 超出即断（与 max_bytes 同值）
images:
  max_count_b64: 4                   # b64_json 模式的 n 上限（响应体 / 内存峰值）
  max_count_url: 10                  # url 模式的 n 上限（响应体恒定小；n 大 = 摊薄到更多账号）
library:                                                     # 上游云存储清单与删除（2026-12-04 新增）
  sync_interval: "10m"                 # 每账号多久同步一次清单
  sync_cache: "1m"                     # 同步结果的缓存 ⇒ 按需同步不会把清单接口打爆
  page_limit: 10                      # 一次同步最多翻几页（cursor 分页，防跑飞）
  delete_batch: 20                     # 一次批量删多少个
files:                                                       # 我们自己签的下载 URL + 缓存（2026-12-04 新增）
  url_ttl:   "1h"                    # 签名 URL 有效期
  retention: "24h"                   # 上游文件保留期（缓存期）—— ⚠️ 必须 ≥ url_ttl；**1h / 24h 可配**
  cache_mode: "url"                  # "url"(默认) | "all" —— ⚠️ **没有 "none"**：url 模式不能不缓存（§9.8）
  secret:    "${FILE_URL_SECRET}"     # HMAC 密钥；只走环境变量，不落配置文件、不进日志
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
quota:   { check_interval: "120m", refresh_interval: "30m", expiry_scan_interval: "60s" }
pool:
  concurrency: 10               # 用户设的并发上界
  resident_ratio: 3             # 队列水位 = 并发 × ratio
  refill_interval: "1s"         # 补货器定时周期
  refill_backoff_max: "30s"     # 补不到号时的退避上限
  token_refresh_before: "24h"   # access_token 剩余不到这个时长就提前刷新
  token_ttl_margin: "5m"        # token 剩余有效期低于此值 ⇒ 不进队列 / 不发出
  import_concurrency: 2         # 批量导入的并发（每号一个出口）
worker:
  refresh_timeout: "30s"        # 单次续期的 ctx 超时
  retire_timeout: "10s"         # 单次退场处理（查状态/落库）的 ctx 超时
  quota_check_timeout: "15s"    # 单次查额度的 ctx 超时
  channel_size: 1024            # 投递通道容量；满了 ⇒ 丢弃 + 计数告警（不阻塞请求线程）
  inspector_interval: "5s"      # 定期巡查周期
  inspector_batch: 5            # 每轮最多处理几条
  watchdog_interval: "10s"      # 看门狗检查周期
  watchdog_timeout: "60s"       # 超过这个时间没心跳 ⇒ 判定 worker 卡住
  watchdog_restart_limit: 3     # 连续重启失败几次 ⇒ os.Exit(1) 交给 supervisor
admin:   { token: "${ADMIN_TOKEN}" }   # 控制台管理令牌;只走环境变量
```

敏感项（代理口令、网关 token、管理密钥）只走环境变量，**不落配置文件、不进日志、不进错误文本**。

---

## 12. 测试策略

- **全离线**：`httptest` 假服务器，任何测试不许打 `chatgpt.com`。
- **搬过来的包原样跑既有测试**（≈43k 行里含大量测试），这是搬运正确性的主要保证。
- 新写部分的覆盖点：清单解析（两种格式）· 入场流程（假 auth 服务）· 装配层 · HTTP 路由与错误码表 · usage 查询 · 控制台 API · 配置解析 · **队列库的并发语义**（FIFO 公平、谓词取不丢件、关闭唤醒等待者、有界满时拒绝、并发 Push/Pop 无竞态）。
- **worker 的覆盖点**（用假 auth/假 quota 服务，不打真上游）：
  - **单一续期通道的幂等**：同一个号被投递两次 ⇒ **只 refresh 一次**（二次判定跳过）；
  - **401 的写序**：refresh 成功后落库发生在回队列之前（用注入的假 store 断言调用序）；
  - **429 → 查额度 → 额度正常 ⇒ 落 `fresh`**、额度为 0 ⇒ 落 `quota_exhausted`；
  - **巡查三职责**：孤儿复位（比对集 = queued ∪ inFlight）、找待续期、到期回池；
  - **通道满 ⇒ 丢弃 + 计数，不阻塞请求线程**；
  - **看门狗**：心跳超时 ⇒ 触发就地重启；连续失败 ⇒ 退出码 1。
- **参考图链路的覆盖点**（全离线，假上游）：
  - **`imagesize`**：PNG / JPEG / WEBP 三种头各一组用例（**含畸形头**）⇒ 解析出正确的宽高；不认识的类型 ⇒ 错误；
  - **四道闸**：超 10 MiB ⇒ **413**；mime 不在白名单 ⇒ **400**（**即使文件名是 .png**）；宽或高 > 4096 ⇒ **400**；3 张 ⇒ **400**；
  - **mime 以实测为准**：上传一个「扩展名 .png、内容是 JPEG」的文件 ⇒ 记成 `image/jpeg`，**不是** `image/png`；
  - **落盘与清理**：请求结束 ⇒ 临时目录被删；**客户端中断** ⇒ 临时目录**仍然被删**；
  - **三步上传**：假上游断言调用序 = `POST /files` → `PUT upload_url` → `POST /files/{id}/uploaded`，且**步 2 用的是同一个客户端**（同代理）；
  - **记账时机**：断言 **`POST /files` 一返回 `file_id` 就写账本**（`state='reserved'`），**在 `PUT upload_url` 之前** ⇒ 崩在传字节时也知道 `file_id`；
  - **上传失败不留垃圾**：步 2 失败 ⇒ 账本里仍有那一行（`state='reserved'`，`deleted_at` 为空）⇒ 清理 worker 之后能删；
  - **删除要先同步**：`image_type='upload'` 的行在**拿到 `library_file_id` 之前不得发 delete-batch** ⇒ 断言调用序 = 同步 → delete-batch；
  - **`file_id` 不跨账号**：两个子请求分给两个账号 ⇒ **各自上传一次**（断言上游收到 2 次 `POST /files`），**不共用 file_id**；
  - **「先取 n 个号」**：池里只有 2 个可用号而请求 n=3 ⇒ **503**，且断言**上游一次都没被调用**（零浪费）；
  - **`n` 上限**：b64 模式 n=5 ⇒ 400；url 模式 n=11 ⇒ 400；
  - **签名 URL**：签发 → 校验通过；**篡改一个字节 ⇒ 404**；**过期 ⇒ 410**；下载端点两跳（第一跳拿 `download_url`，第二跳拿字节）；
  - **会话 ID 找回**：生成 n=3 ⇒ 响应头有 `X-Gptimg2-Session-Id` ⇒ `GET /v1/sessions/{id}` ⇒ 返回 **3 个** url；⚠️ **3 个子请求有 3 个不同的上游 conversation_id** ⇒ 对外的 session_id **不是**其中任何一个；
  - **会话 = 一组行**：断言 **库里没有第二张会话表**，`session_id` 相同的行恰好 3 条，且 `created_at` / `expires_at` 一致；
  - **账号维度清空**：造 2 个账号的各 3 行 ⇒ 封其中一个 ⇒ 断言只删了那个账号的 3 行，另一个账号的不受影响；
  - **会话归属校验**：A key 的 session ⇒ 用 B key 查 ⇒ **404**（不泄露存在性）；
  - **会话过期** ⇒ **410**；会话下所有图都删了 ⇒ **410**；
  - **缓存模式**：`cache_mode="url"` + b64 模式 ⇒ 断言上游生成图**被删**（且账本行 `deleted_at` 有值、`session_id` 为空、**响应头没有** `X-Gptimg2-Session-Id`）；`cache_mode="all"` + b64 模式 ⇒ 断言**没删**、且能用 session_id 找回；
  - **TTL 关系**：配置 `retention < url_ttl` ⇒ **启动报错**（配置校验）；
  - **`upstream_files` 记账**：上传成功后**立刻**记一行（`image_type='upload'`）；生图成功后记一行（`image_type='download'`）；两者都带 `conversation_id`；
  - **本地 `file_id` 存裸 id**：断言落库的是 `file_…`（**不含 `sediment://`**）⇒ 能与清单接口的 `file_id` 直接对上；
  - **远程 `image_url` 的防护**（全离线，假代理服务器）：`http://` 正常地址 ⇒ 拉回来并过四道闸；`http://127.0.0.1/` 与 `http://10.0.0.1/` ⇒ **400**；`ftp://` ⇒ **400**；**带 302 的响应 ⇒ 不跟随**（断言第二跳没被请求）；响应体超上限 ⇒ 断开并报错；
  - **云存储两段式**（全离线，假上游）：清单接口返回 2 条 ⇒ 断言 `upstream_files` 被 upsert 且**补齐** `library_file_id` / `parent_directory_id` / `file_name` / `bytes`（用上游给的 `file_size_bytes`）；`trashed_at != null` 的条目**被跳过**；
  - **批量删除的部分失败**：批次里一条成功一条失败 ⇒ 断言**只给成功那条写 `deleted_at`**；失败那条**下一轮还会被重试**（不能整批当成功）；
- **凭据卫生**：测试只用占位值（`test-access-token`）；错误文本里不回显 token / cookie / 邮箱 / 签名密钥。

---

## 13. 风险与未实测项

| # | 风险 | 缓解 |
|---|---|---|
| R1 | **纯协议注册出来的号寿命 13 分钟 ~ 6 小时**（风控回溯停用） | 池子里以**存量可用号**为主，注册只是补充；控制台要能一眼看出号的状态与存活时间 |
| R2 | **一号一身份（同号永远同出口）的货源还没到手**（resin / IPv6 段） | 代理库先做扎实，配置留好；没货源时用代理池文件顶 |
| R3 | **一个出口承载多个号生图会不会被关联** —— 未实测 | 控制台记录每号的出口；先小规模验证 |
| R4 | ~~`file_id` 跨请求复用未实测~~ | ✅ **已定**（2026-12-04）：`file_id` **同账号跨请求可以复用，跨账号不行** ⇒ n 个子请求分给 n 个账号 ⇒ **n×m 次上传**（§9.2） |
| R5 | `internal/so` 的 VM 未解（`so: vm unresolved`） | auth 域可跳过 so；chat 域实测能过（2026-12-01 实测通过） |
| R6 | **真实账号端到端验收从未做过**（gptrgtry 的 `P2-7` 至今是 human 卡） | v1 验收必须真跑一次：登录 → 导入 → 生图 → 下载 PNG |
| R7 | **启动时可能捞进已被风控吊销的号** —— 准入只挡「过期」，挡不住「被吊销」 | 有意识取舍：边用边死（401 → 续期消费者 → 失败 → dead），换号重试接住；不做启动时批量验活（启动要快） |
| R8 | **refresh token 每次使用都轮换** ⇒ 并发续期会把好号误判成死号 | 单一续期通道 + 单一消费者 + 消费时二次判定（§6.5.1）；且**先落库后回队列**（§6.5.3） |
| R9 | **躺着没被用过的号会静默过期**（10 天后 token 全废） | 定期巡查职责②：扫到剩余 <24h 就投续期通道（§6.5.7） |
| R10 | **429 归因错误**：把「额度用完」当成「请求频繁」，号被无限期冷却 | 每次 429 都查额度再定状态（§6.5.4） |
| U1 | ~~上游删除资产的端点与语义未实测~~ | ✅ **已定**（2026-12-04，**实证**）：删除端点 = `POST /backend-api/files/library/files/delete-batch`（批量，可一次删多个）；但**删除需要清单接口才有的三个字段**（`library_file_id` / `parent_directory_id` / `file_name`）⇒ 设计成**两段式：先同步清单、再批量删**（§9.7.1、§8.1） |
| U2 | ~~上游资产 URL 的形态与有效期未实测~~ | ✅ **已定**（2026-12-04）：上游资产 URL **需要 Bearer 鉴权**（上游抓包实证：`download_url` 指向 `chatgpt.com/backend-api/estuary/content?...`，要账号 token）⇒ 「直接返上游 URL」**不可行** ⇒ 改成**返我们自己签的 URL**（`/v1/files/{token}`，1h 有效，**不落盘**，§9.5）。⚠️ **残余风险**：上游若给的是**免鉴权但有时效**的 URL，语义更好但我们用不上 —— 不影响，因为 URL 是我们自己签的 |
| U3 | **账号云存储 500MB 上限** —— 不及时删上游文件 ⇒ 生图直接失败 | `upstream_files` 账本 + 两段式清理（同步清单 → 批量删，§9.7.1）+ **存储压力兜底**（某账号未删字节逼近上限 ⇒ 立刻清最老的）；⚠️ **字节数用上游清单的 `file_size_bytes`**（我们自己估的不准） |
| U4 | **上游 `asset_pointer` 前缀**（`sediment://` vs `file-service://`） | 上游抓包实证 `sediment://` ⇒ 用它；`file-service://` 只在解析侧被认过（**发送侧未实证**）⇒ v1 只发 `sediment://` |
| U5 | **批量删除可能部分失败** | **逐条判 `success`**（不是看整体 `success`）⇒ 失败的 `deleted_at` 留空 ⇒ 下一轮再试；⚠️ **整批当成功 = 永久泄漏**。另：`image_type='upload'` 的参考图**同步到之后立刻删**（删不掉就记账，等压力兜底）；`image_type='download'` 等保留期 |
| U6 | ~~`size` / `quality` 我们不支持却接受~~ | ✅ **已定**（2026-12-04）：**都实现了** —— `size` → `aspect_ratio` 映射（§4.12.3.1）、`quality` → 提示词软实现（§4.12.3.2）⇒ **不再是「忽略」**，**不再回显 `X-Gptimg2-Ignored-Params`** |
| U7 | ~~远程 `image_url` 带来的 SSRF~~ | ✅ **已定**（2026-12-04）：**v1 做**，但**我们**经代理拉取 + 七道防护（协议白名单 / 走代理 / 私网拒绝 / 禁跟随重定向 / 大小上限 / 超时 / 数量上限，§9.6）⇒ 攻击面不是零，但被这七道压住 |
| U8 | **DNS rebinding 残余风险**（代理侧解析 DNS ⇒ 我们判定的 IP 与实际连到的 IP 可能不同） | **未完全消除**。缓解：禁跟随重定向 + 限响应大小 + 走第三方出口代理（不在我们机房网段）。⚠️ **这是本设计里已知未闭合的风险**，实现时不要在防护表上偷工 |
| U11 | **删上游会话是否连带删附件，未实测** | 若**会** ⇒ b64 模式可以不逐文件删（省一批调用）⇒ **待实测**。⇒ **但逐文件删仍要做**（文件可能不在会话里，比如清单里那些不是本次会话产生的）。⇒ 实测结论回填本行 |
| U12 | **会话 ID 泄露 ⇒ 别人拿我们的图** | ① **`GET /v1/sessions/{id}` 必须带 API Key**（会话 ID **不是**凭证）；② **校验归属**（`upstream_files.api_key_id` ≠ 当前 key ⇒ **404**，不泄露存在性）—— ⚠️ **这一列是「不建会话表」的代价，不能省**；③ 会话 ID 是**随机不可猜**的（UUID）；④ 到期即失效（`expires_at`） |
| U10 | **半截上传的文件可能不在 library 清单里**（步 2 失败 ⇒ 上游没登记 ⇒ 清单列不出 ⇒ 清单删不到它） | 缓解①：**用同一个 `upload_url` 重传**（Put Blob 覆盖同一个 blob ⇒ 幂等）⇒ 传完走步 3；缓解②：仍失败就**记账 + 告警**（`state='reserved'`），等上游自己回收（Azure blob 生命周期）⇒ **不会丢账，但可能占一点空间直到上游回收** |
| U9 | **清单接口的条目状态**（`state` 可能不是 `ready`；`expires_at` / `trashed_at` 非空表示已失效） | 同步时**跳过 `trashed_at != null`** 的条目；只对 `state == "ready"` 的发删除；其余的记账但不删 |

---

## 14. 明确不做（v1）

分布式控制面 · **mask 局部编辑**（图生图 v1 做，mask 不做）· 可观测性指标 · 手机短信 · 账号健康探针 worker · IPv6 代理服务端 · 账号注册之外的任何上游逆向扩展 · **代理池文件写回**（只读）· **代理库存表 `proxy_entries`**（不建，绑定关系从账号表反查）· **等号模式**（池空就 503，不排队等号；`queue.PopWait` 先写好先测好，暂不接）· **跨节点共享账号池**（多节点时每个节点一个独立池子，号不共享 ⇒ `pool.Scheduler` 的 DB 租约整套不接线）
