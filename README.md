# GameLobby · 游戏大厅 / 匹配 / 结算（第二个求职项目）

在 [Moon 框架](https://github.com/sniper00/moon) 上二次开发：Moon 负责客户端连接，
C++ 负责匹配与 Elo，Python 大厅负责状态机与结算，[GameNet](https://github.com/Huhuhuc/GameNet) 的
`scene_server` 负责真实战斗。

```
player ──TCP 行JSON──▶ Moon(8889, Lua actor) ──▶ lobby(8890, asyncio)
                                                  ├─ 组队/排队/确认/分房
                                                  ├─ ctypes 调 matcher.so（C++ 匹配 + 个人 Elo）
                                                  ├─ 每场拉起 GameNet scene_server（--team-size）
                                                  └─ MySQL(players/results) + Redis(榜单 zset)
```

## 快速开始

需要 Docker Desktop（Linux 容器）。按以下目录布局克隆两个仓库，并准备 Moon 运行时：

```text
workspace/
├── GameNet/               # 本仓库；为 lobby 提供 scene_server 和 replay
├── GameLobby/             # 本仓库；Dockerfile 可构建验证镜像
└── OpenSource/runtime/    # Moon 发布包运行时（含 moon、lualib、libc6.deb；Linux x86_64）
```

Moon 上游是 [sniper00/moon](https://github.com/sniper00/moon)，从发布包下载
[Linux runtime](https://github.com/sniper00/moon/releases/download/prebuilt/moon-linux.zip) 后解压到上述位置。
本仓库分发自己的 Lua 脚本，不提交运行时；`compose.yaml` 依赖相邻的 `../GameNet` 和 `../OpenSource/runtime` 挂载。
Moon 容器使用 `debian:trixie-slim`（glibc ≥ 2.38），因为上游的 `moon-linux.zip` 需要该版本。镜像名默认为 `gamelobby-verify:latest`，按下方步骤构建即可。
`check` 服务位于 `test` profile，普通 `docker compose up` 不会并发启动它；`verify.sh` 会以一次测试执行显式启动。

```sh
git clone https://github.com/Huhuhuc/GameNet.git
git clone https://github.com/Huhuhuc/GameLobby.git
# 准备好 workspace/OpenSource/runtime 后：
cd GameLobby
docker build -t gamelobby-verify:latest .
export LOBBY_IMAGE=gamelobby-verify:latest
docker compose -p glabtest up -d --wait
sh verify.sh                      # 算法单测 + 全流程集成 + MySQL/Redis 对账
sh verify.sh --load               # 追加 20 客户端并发排队压测
docker compose -p glabtest down
```

> 验证镜像需能从 Docker Hub 拉取 `debian:bookworm-slim`、`mysql:8.4`、`redis:7-alpine`。Moon 运行时不在本仓库内；
> 请从上游发布包获取，或使用自己的 Moon 构建。

> 压测注意：对局时长 `BATTLE_SECONDS` 默认 45s、排队超时 `QUEUE_SECONDS` 默认 90s；
> 20+ 客户端同时排队时，若不等压测 env（`BATTLE_SECONDS=5 QUEUE_SECONDS=300`），
> 刷不到对手的票据会被按规则踢出队列，**这不是服务端 bug**。`verify.sh --load`
> 会自动切换并恢复。

协议见 [docs/PROTOCOL.md](docs/PROTOCOL.md)，设计与取舍见 [docs/DESIGN.md](docs/DESIGN.md)。

## 本次改进清单（实习阶段）

| 类别 | 改进 |
|---|---|
| 正确性 | 修 `winner` 编码写反（`0=平局,1=team0胜,2=team1胜`），并加断言；`accept` 增加 `phase=="confirm"` 守卫防重复开局 |
| 公平性 | Elo 改为**个人 vs 对手均分**：同队 1200/1000/800 对均分 1000 胜 → `+8/+16/+24`（K=32，极端评分兜底方向不倒挂） |
| 断线 | 排队/确认期间断线不产生僵尸票据；断线者立即清出在线表可重登；进行中断线保留至 `battle()` 的 `finally` 统一收尾；已确认者超时/被取消后只对有连接者恢复排队 |
| 健壮性 | 超长行返回 `line_too_long` 并断开；数字解析错误返回明确错误码；`top [n]` 带上限 [1,50]；断线收尾 `disconnect()` 不再 KeyError |
| 可观测性 | lobby 每约 5 秒打印 `metrics users/queue/games/invites`；每场 GameNet 退出打印 `SUMMARY`/`TICK_US` |
| 工具 | `verify.sh` 一键验收；`tests/verify_result.py` MySQL↔Redis 对账；`tests/load_queue.py` 并发排队压测；`docs/PROTOCOL.md`、`docs/DESIGN.md` |
| 环境 | 统一 LF 换行（原 CRLF 导致 `/project/src/lobby.py\r` 启动失败）；compose 镜像提供本机默认值 |

## 最近一次验收结果（Docker，2026-12-23，`verify.sh --load`）

```
== algorithm tests ==        PASS C++ matcher, personal Elo and party integrity
== integration tests ==      PASS invalid command rejections and top n
                             PASS cancel ... (survivor requeued)
                             PASS reconnect: rating=1000 games=0 preserved in DB
                             PASS 1v1: kills=[1, 0] dA=16 dB=-16
                             PASS 3v3: teams=3+3 kills=[3, 0]
                             PASS party integrity: 5v5 teams=[blue, red] kills=[5, 0]
                             PASS confirm-phase disconnect: no zombie ticket, reconnect works, next match forms
                             PASS playing-phase disconnect: arena still settled
                             ALL LOBBY INTEGRATION TESTS PASSED
== reconciliation ==          verify: players=28 results=4 leaderboard=28
                             OK: mysql players == redis leaderboard
== load test ==              clients=20 settled=20/20 elapsed=18.6s errors=0
                             (BATTLE_SECONDS=5 QUEUE_SECONDS=300; 40 客户端单独跑 40/40、32.8s)
```

集成测试开始时会清空 MySQL `players/results` 与 Redis 榜单，排名断言可复现。
每场对局的回放 `.gn` 写入 Docker 命名卷 `glabtest_records`（容器内 `/records`），已由 GameNet `replay` 逐 tick 校验。
导出某场回放：`docker compose -p glabtest cp lobby:/records/<mid>.gn ./<mid>.gn`。

## 目录

| 路径 | 说明 |
|---|---|
| `moon/main.lua` `moon/player.lua` | Moon 网关：每连接一个 Lua actor，转发到 lobby |
| `src/lobby.py` | 大厅状态机、超时调度、结算、命令处理 |
| `src/matcher.cpp` | C++ 匹配搜索（票据不可拆）+ `elo_delta`/`elo_individual` |
| `src/matching.py` | ctypes 封装 + 队列选择入口 |
| `src/arena.py` | 每场对局的 GameNet 子进程与座位连接管理 |
| `src/store.py` | MySQL 玩家/结果表 + Redis 榜单；幂等结算 |
| `tests/algorithm.py` | 匹配 / 个人 Elo 单测与基准 |
| `tests/integration.py` | 全流程集成测试（含断线、取消、重连、预组队） |
| `tests/load_queue.py` | 并发排队压测（需短对局 env） |
| `tests/verify_result.py` | MySQL 与 Redis 榜单对账 |
| `verify.sh` | 一键验收脚本 |
| `docs/PROTOCOL.md` `docs/DESIGN.md` | 协议与设计文档 |

## 已知限制

- 单进程单事件循环，`CAPACITY` 默认 4 场并发；未做多实例拆分。
- 重连是重新登录保留积分/场次，不能在 playing 中重连续打。
- 邀请覆盖式、30 秒有效；无好友/黑名单。
- 测试在 Docker 内网回环完成；公网部署需调整监听地址与鉴权。
