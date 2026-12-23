# GameLobby 协议（行 JSON，TCP）

客户端连接 **Moon 网关 8889**；Moon 为每条连接起一个 Lua actor，把请求原样转发给大厅
**8890**（`lobby.py`），再把响应写回。一行一个请求，一行一个响应（`\n` 结尾）。

- 请求：纯文本命令，空格分隔，例如 `queue 1`、`accept <match_id>`
- 响应：单行 JSON `{"ok": true, "data": ...}` 或 `{"ok": false, "error": "<code>"}`
- 第一条命令必须是 `login <name>`（`[a-zA-Z0-9_]{1,24}`），否则返回 `login_first`
- 单行上限 2048 字节；超长返回 `line_too_long` 并断开

## 命令一览

| 命令 | 前置状态 | 成功返回 data | 常见错误码 |
|---|---|---|---|
| `login <name>` | 未登录 | 玩家状态（见下） | `invalid_name`、`already_online` |
| `status` | 已登录 | 玩家状态（含队伍、倒计时、实体视图） | — |
| `invite <name>` | 队长、idle | 仅返回自身状态（邀请无应答包） | `cannot_invite`、`party_full` |
| `join <leader>` | 被邀请者、idle | 自身状态（party 已变） | `no_invite`、`cannot_join` |
| `leave` | 任意 idle 队伍 | 自身状态，并把自己从原队伍移出 | `party_busy` |
| `queue <1\|3\|5>` | 队长、idle、队伍人数 ≤ size | 自身状态（`state=queued`） | `cannot_queue`、`invalid_size` |
| `cancel` | queued 或 confirm | 自身状态 | `not_cancellable` |
| `accept <mid>` | confirm | 自身状态 | `expired` |
| `play <dx> <dy> <skill>` | playing | 自身状态（`entities` 已更新） | `invalid_action` |
| `top [n]` | 已登录 | `[[name, rating], ...]`，n∈[1,50]，默认 10 | `invalid_top` |
| 其它 | — | — | `unknown_command` |

`play` 的语义：`dx/dy ∈ {-1,0,1}`；`skill`：`-1`=复活（Action::Respawn），`0`=无动作，
`1`=技能1（slash），`2`=技能2（bolt），`3`=focus。大厅把 `play` 转成 GameNet 的
`InputCmd{dx,dy,action,skill_id}`。

## 玩家状态对象

```json
{
  "state": "idle | queued | confirm | allocating | playing | settling",
  "party": ["alice", "bob"],        // 当前队伍成员（队长在首位）
  "rating": 1016, "games": 1,       // 个人 Elo 与已结算场数
  "mid": "<32位hex>",               // confirm 及之后：当前对局 id
  "connected": true,
  "last": {                         // 最近一场结算回执（服务端保留）
    "id": "...", "teams": [[...],[...]], "winner": 1,
    "kills": [1, 0], "changes": {"alice": 16, "bob": -16}
  },
  "teams": [[...],[...]],           // confirm 及之后：两队成员
  "confirmed": 1,                   // 已确认人数
  "remaining": 7.4,                 // 确认/对局剩余秒数
  "entities": {"alice": [1,111,25,100,50,0]} // playing：各玩家 [id,x,y,hp,mp,score]
}
```

`winner` 编码：**0=平局，1=第0队胜，2=第1队胜**。`kills` 为两队击杀总数。

## 状态机

```
idle --invite/join--> idle(party≥2) --queue--> queued --cancel--> idle
queued --成对--> confirm --全部 accept--> allocating --arena 成功--> playing
confirm --cancel 或 超时--> 本场作废；已确认且有连接者回 queued，其余 idle
playing --BATTLE_SECONDS--> settling --结算入库--> idle（last=回执）
```

- 断线：queued/confirm 时会 `cancel`；playing/allocating/settling 时保留实体直到结算，
  结算后清理；idle 断线立即清理。断线者不能留下排队票据（`restore()` 会检查连接）。
- 确认超时（默认 10s）或有人 `cancel`：**整场作废**，未确认者回到 idle，已确认者若仍在线
  按其原票据回到队尾继续排队。

## 与 GameNet 的接口（arena.py）

每场对局在 `allocating` 阶段由大厅拉起：

```
/tmp/net/scene_server --port 0 --width 8 --height 8 --radius 12 \
  --team-size <每队人数> --record <records/<mid>.gn>
```

按 `teams` 顺序给每个座位建立连接，座位号即 GameNet 玩家 id（1..2N），因此
`id-1` 的除法把玩家自然分成两队。`play` 写 `InputCmd` 帧；结算时先 `close` 座位、
再 `replay <record> quadtree` 校验回执文件，从中读最后 `T` 帧的 `S` 行（得分）汇总为
`kills=[team0总分, team1总分]`。大厅以 `kills` 判定胜负并按**个人 Elo**结算。
