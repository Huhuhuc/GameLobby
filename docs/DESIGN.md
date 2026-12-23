# GameLobby 设计说明（实习阶段版）

## 1. 目标与验收

一个可讲清楚、可复现的“大厅/匹配/结算”系统：**Moon(Lua 网关) → 大厅(状态机) →
C++ 匹配/Elo → GameNet 战斗 → MySQL/Redis 持久化与榜单**。验收脚本走完整链路：
组队 → 排队 → 确认 → 分房 → 真实入场 → 对局 → 结算 → 查榜 → 对账。

## 2. 架构

```
客户端(TCP 行 JSON)
   │  8889
   ▼
Moon (Lua actor, moon/main.lua + player.lua)
   │  8890 转发（每连接一 actor，独占一条到 lobby 的长连接）
   ▼
lobby.py (asyncio 单事件循环，状态机拥有者；运行在 GameLobby 仓库)
   ├── matcher.cpp  (ctypes: select_teams / elo_delta / elo_individual)
   ├── arena.py     (每场拉起 GameNet scene_server；座位=玩家；play 写 InputCmd)
   └── store.py     (pymysql + redis；settle 幂等；榜单 zset)
```

职责与边界：

| 模块 | 拥有什么 | 不做什么 |
|---|---|---|
| Moon | 每条 TCP 连接的收发、断线检测 | 不理解业务状态 |
| lobby | 用户/队伍/票据/对局状态机、超时、结算、排行 | 不跑战斗逻辑 |
| matcher(C++) | 组队不拆队的搜索 + Elo 计算 | 不碰网络/存储 |
| arena + GameNet | 一局对局的模拟、权威回放校验 | 不直接写玩家评分 |
| store | 持久化与缓存一致性 | 不含业务状态机 |

## 3. 状态机

玩家状态：`idle → queued → confirm → allocating → playing → settling → idle`

- `queued → confirm`：调度器（每 100ms）调用 `matcher.select`，匹配出 `2*size` 个座位；
  队票作为一个整体分到蓝/红一侧，**预组队不拆**。
- `confirm → allocating`：全员 `accept` 后触发 `battle()`；任一 `cancel` 或超时
  （`CONFIRM_SECONDS`, 默认 10s）→ 整场 `abort`，已确认且在线者按原票据重回队尾，
  未确认者回到 idle。
- `allocating → playing`：arena 启动成功且全员在线（失败则 abort 并清理断线者）。
- `playing → settling → idle`：对局时长 `BATTLE_SECONDS`（默认 45s）后 `arena.result()`
  **用 GameNet replay 校验录像**，从最终帧统计每队击杀，写入 `results` 并更新
  `players.rating/games` 与 Redis 榜单；写库用同一 `match_id` 保证幂等。

断线处理（本次重点加固）：
- 排队/确认阶段断线 = `cancel`；确认超时或取消都**不会留下僵尸票据**。
- 排队/确认阶段被 `cancel` 的断线者会从在线表移除，可立即重登（不再 `already_online`）。
- 进行中（allocating/playing/settling）断线者仍保留在表内，`battle()` 的 `finally`
  统一收尾（`disconnect()`），不会留下永久占位的用户。

## 4. 匹配与个人 Elo

`matcher.cpp` 的 `select_teams`：以队首为锚点（最多 16 个锚点），在 MMR 窗口
（`60 + 30*age/2000`，上限 600；可切 FIFO）内取最多 12 张票据，按“每队座位数”
做回溯分配（票据不可拆），代价 = |总分差|*10 + 跳过票数，取最小。

个人 Elo（`elo_individual(rating, opponent_avg, result)`，K=32）：
- 每名玩家以自己的 rating 对比**对手队伍的平均分**，而不是全队套同一个 delta。
- 决胜场胜者至少 +1、败者至少 -1（极端评分兜底，方向不倒挂）。
- 实测分布（同队 1200/1000/800 对均分 1000 胜）：`+8 / +16 / +24`；
  同分对局固定 ±16；弱旅 1000 赢红均 1200：`+24`。
- `winner` 编码：**0=平局，1=第 0 队胜，2=第 1 队胜**（曾写反，已修并加断言）。

## 5. 输入健壮性

- 行协议：第一条必须 `login`，名字 `[a-zA-Z0-9_]{1,24}`；单行超过 StreamReader
  limit（2048）返回 `line_too_long` 并断开，防止长行打爆内存。
- 数值解析失败返回 `invalid_size`/`invalid_top` 等明确错误码，不再 `backend_error`。
- `play` 参数校验（dx/dy∈{-1,0,1}，skill∈{-1,0,1,2,3}）并在非 playing 状态拒绝。
- `accept` 用 `phase=="confirm"` 守卫，避免重复触发 `battle()`。

## 6. 可观测性

- lobby 每 50 个调度周期（约 5 秒）打印一行：
  `metrics users=<在线用户> queue=<队列票据> games=<进行中对局> invites=<待接受邀请>`
- 每场对局 GameNet 退出时打印 `SUMMARY ...` 与 `TICK_US avg/p50/p99/max`；
  lobby 日志有 `PASS replay <ticks> ticks, 1 rooms` 每场一行。
- `tests/verify_result.py`：对账脚本，比较 MySQL `players` 与 Redis 榜单 zset。

## 7. 测试矩阵

| 测试 | 覆盖 |
|---|---|
| `tests/algorithm.py` | 匹配：1v1/3v3/5v5、票据不可拆、MMR 窗口与 FIFO 基准；个人 Elo 分布、平局、极端兜底 |
| `tests/integration.py` | 非法指令与 `top n`；排队取消；确认取消（幸存者重排）；重连保留积分场次；1v1 真实开打+结算+查榜+Elo；3v3；5v5 预组队不拆；确认阶段断线→无僵尸票据、可重登、能再匹配；playing 断线仍按时结算 |
| `tests/load_queue.py` | 并发排队压测：20/40 客户端同时 1v1 排队并打完，验证无重复匹配/卡死（用例设计：已达标者继续当陪练，直到全员达标再统一退出） |

## 8. 已知限制（诚实清单）

- 单进程单事件循环；`CAPACITY` 默认 4 场并发。压测显示 40 客户端约 33 秒全部跑完（短对局配置）。
- 持久化在 `settle()` 用单连接事务 + 幂等 `match_id`；未做多实例分区/主从。
- 压测需要把 `BATTLE_SECONDS` 调短、`QUEUE_SECONDS` 放宽（默认 45s/90s 在 20+ 客户端
  下会让等不到对手的票据按规则超时踢出，不是 bug）。
- 重连是“重新登录保留积分”，没有在 playing 中重连回同一个座位。
- 邀请只有覆盖式、30 秒有效；没有好友/黑名单。
