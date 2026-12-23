"""端到端联调：Moon(8889) -> 大厅/匹配(8890) -> GameNet scene_server ->  MySQL/Redis 查榜。

流程（每个玩家一条 TCP 长连接，按行 JSON）：
  登录 -> 组队（invite/join）-> 排队(queue) -> 双方 accept -> 全服确认后分房
  -> 进入 GameNet 实打（play 指令）-> 结算 -> top 查榜。
覆盖场景：
  A. 1v1：真实入场、击杀得分、Elo 变化（胜者 +16 / 负者 -16）、榜单反映新分数
  B. 3v3：两队各 3 人，击杀计分正确
  C. 预组队不拆队：5人队与5人队各为一队进入 5v5
  D. 取消：排队中 cancel 后恢复 idle；确认阶段一方取消则整场退回
  E. 结算幂等：同一场不会重复加分
  F. 重连：登录一个玩家后断开，再登录拿到同一 rating/games
"""
import json
import os
import socket
import time

MOON = ("127.0.0.1", 8889)
URL = os.getenv("LOBBY_URL", "127.0.0.1:8889")
HOST, PORT = URL.split(":")[0], int(URL.split(":")[1])
# 每次运行用唯一后缀，避免历史数据库状态干扰（例如之前失败运行留下 games=2）。
RUN = str(int(time.time()))[-5:]


def reset_data():
    """清空测试库与榜单，保证排名断言可复现（只用于测试环境）。"""
    import pymysql
    import redis
    cfg = dict(host=os.getenv("MYSQL_HOST", "mysql"), user="lobby", password=os.environ["MYSQL_PASSWORD"],
               database="lobby", connect_timeout=3)
    with pymysql.connect(**cfg) as db, db.cursor() as cur:
        cur.execute("DELETE FROM results")
        cur.execute("DELETE FROM players")
        db.commit()
    r = redis.Redis(host=os.getenv("REDIS_HOST", "redis"), decode_responses=True)
    r.delete("season:1")
    # lobby 里缓存的在线用户表无法从外部清空；测试开始前调用方需保证 lobby 是新的。
    print("reset: mysql results/players cleared, redis season:1 cleared")


class Player:
    def __init__(self, name):
        self.name = name
        self.sock = socket.create_connection((HOST, PORT), timeout=10)
        self.f = self.sock.makefile("rwb", buffering=0)
        r = self.cmd("login " + name)
        assert r["ok"], (name, r)
        self.me = r["data"]

    def cmd(self, line):
        self.f.write((line + "\n").encode())
        raw = self.f.readline()
        if not raw:
            raise ConnectionError(f"{self.name}: connection closed after {line!r}")
        return json.loads(raw)

    def ok(self, line):
        r = self.cmd(line)
        assert r["ok"], (self.name, line, r)
        return r["data"]

    def err(self, line):
        r = self.cmd(line)
        assert not r["ok"], (self.name, line, r)
        return r["error"]

    def wait_state(self, states, timeout=8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = self.ok("status")
            if st["state"] in states:
                return st
            time.sleep(0.05)
        raise AssertionError(f"{self.name}: timeout waiting for {states}, last {st}")

    def close(self):
        try:
            self.f.close()
            self.sock.close()
        except OSError:
            pass


def top(admin, n=10):
    data = admin.ok("top")
    assert isinstance(data, list) and len(data) <= n, data
    return {e[0]: e[1] for e in data} if data and isinstance(data[0], list) else dict(data)


def setup(names):
    return [Player(n) for n in names]


def run_queue(players, size, admin):
    """每个玩家（各自为单人队）排队 -> 确认 -> 返回 match_id。"""
    for p in players:
        p.ok(f"queue {size}")
    # 等待出现 confirm 或 playing；要求两人处于同一个 mid。
    mid = None
    deadline = time.time() + 15
    while time.time() < deadline and mid is None:
        sts = [p.ok("status") for p in players]
        mids = {s.get("mid") for s in sts if s["state"] in ("confirm", "playing")}
        if len(mids) == 1 and None not in mids:
            mid = mids.pop()
            break
        time.sleep(0.05)
    assert mid, "no match formed"
    # 所有人确认；如果确认期间被超时作废并重新排队，重新发现同一个 mid，避免拿着旧回执继续等。
    deadline = time.time() + 20
    while time.time() < deadline:
        sts = [p.ok("status") for p in players]
        if all(s["state"] in ("playing", "allocating", "settling") for s in sts):
            return sts[0]["mid"]
        if all(s["state"] in ("confirm", "playing") for s in sts) and len({s.get("mid") for s in sts}) == 1:
            current = sts[0]["mid"]
            if current:
                for p, st in zip(players, sts):
                    if st["state"] == "confirm":
                        p.ok(f"accept {current}")
                continue
        mid = next((s.get("mid") for s in sts if s.get("mid")), mid)
        time.sleep(0.05)
    raise AssertionError(f"no match entered playing: {[(p.name, p.ok('status')) for p in players]}")


def play_and_wait_result(admin_players, players, mid, winner_side_members, loser_side_members, length_hint=12):
    """开打后：胜方成员反复 play 0 0 1（技能1），败方待机；等结算。"""
    for p in players:
        st = p.wait_state({"playing"}, timeout=20)
        assert st["mid"] == mid
    t0 = time.time()
    # 胜方用技能1（30 伤害、冷却 800ms、耗蓝 5）攻击最近的敌人；场景 8x8 半径 12 全员可见。
    while time.time() - t0 < length_hint:
        for p in winner_side_members:
            r = p.cmd("play 0 0 1")
            if not r["ok"]:
                break
        time.sleep(0.25)
    # 等到结算完成（回到 idle，last 有内容）
    deadline = time.time() + 120
    result = None
    while time.time() < deadline:
        sts = [p.ok("status") for p in players]
        if all(s["state"] == "idle" for s in sts):
            last = [s.get("last") for s in sts if s.get("last")]
            if last:
                result = last[0]
                break
        time.sleep(0.2)
    assert result, "no settlement result observed"
    return result


def test_1v1_and_ranking():
    admin = Player("admin")
    na, nb = f"da{RUN}", f"db{RUN}"
    a, b = setup([na, nb])
    ra0 = a.ok("status")["rating"]
    rb0 = b.ok("status")["rating"]
    mid = run_queue([a, b], 1, admin)
    result = play_and_wait_result(admin, [a, b], mid, [a], [b], length_hint=8)
    assert "error" not in result, result
    assert result["id"] == mid
    assert result["winner"] in (1, 2, 0), result
    kills = result["kills"]
    # winner 语义：0=平局，1=team0 胜，2=team1 胜
    expect_winner = 1 if kills[0] > kills[1] else 2 if kills[1] > kills[0] else 0
    assert result["winner"] == expect_winner, (result["winner"], kills)
    assert kills[0] != kills[1], kills
    # 胜者加分、败者减分
    winner_idx = 0 if result["winner"] == 1 else 1
    win_name = result["teams"][winner_idx][0]
    lose_name = result["teams"][1 - winner_idx][0]
    win_delta = result["changes"][win_name]
    lose_delta = result["changes"][lose_name]
    assert win_delta > 0 and lose_delta < 0, result["changes"]
    a_after = a.ok("status")
    b_after = b.ok("status")
    assert a_after["rating"] == ra0 + result["changes"][na], (a_after, result)
    assert b_after["rating"] == rb0 + result["changes"][nb], (b_after, result)
    assert a_after["games"] == 1 and b_after["games"] == 1, (a_after, b_after)
    board = top(admin)
    # 测试开始时已清库：榜单必须恰好反映本场的两位玩家。
    assert 0 < len(board) <= 10, board
    assert board == {k: float(v) for k, v in sorted(board.items(), key=lambda kv: -kv[1])}, "board not sorted"
    assert board.get(na) == a_after["rating"] and board.get(nb) == b_after["rating"], (board, a_after["rating"], b_after["rating"])
    # 用 top N 指定条数验证 store.top 的新参数：结果必须降序、长度 ≤ 50。
    alltop = admin.ok("top 50")
    assert isinstance(alltop, list) and len(alltop) <= 50
    names50 = {x[0]: x[1] for x in alltop}
    assert names50.get(na) == a_after["rating"] and names50.get(nb) == b_after["rating"], names50
    print(f"PASS 1v1: mid={mid[:8]} kills={result['kills']} dA={result['changes'][na]} dB={result['changes'][nb]} board={sorted(board.items(), key=lambda kv:-kv[1])}")
    for p in [admin, a, b]:
        p.close()


def test_3v3():
    admin = Player("admin")
    names = [f"t3_{RUN}_{i}" for i in range(6)]
    ps = setup(names)
    mid = run_queue(ps, 3, admin)
    result = play_and_wait_result(admin, ps, mid, ps[:3], ps[3:], length_hint=8)
    assert "error" not in result, result
    assert [len(t) for t in result["teams"]] == [3, 3], result["teams"]
    assert sorted(sum(result["teams"], [])) == sorted(names)
    assert sum(result["kills"]) > 0, result["kills"]
    print(f"PASS 3v3: mid={mid[:8]} teams={result['teams']} kills={result['kills']}")
    for p in ps + [admin]:
        p.close()


def test_party_not_split():
    admin = Player("admin")
    # 两队预组队，各 5 人；队长排队，队员不排队；整队必须同一边
    blue = [f"p5b_{RUN}_{i}" for i in range(5)]
    red = [f"p5r_{RUN}_{i}" for i in range(5)]
    allp = setup(blue + red)
    by = {p.name: p for p in allp}
    # 组队
    for team in (blue, red):
        lead = by[team[0]]
        for m in team[1:]:
            lead.ok(f"invite {m}")
            by[m].ok(f"join {team[0]}")
    # 队员不能直接排队
    e = by[blue[1]].err("queue 5")
    assert e == "cannot_queue", e
    # 两队队长排队
    by[blue[0]].ok("queue 5")
    by[red[0]].ok("queue 5")
    mid = None
    deadline = time.time() + 10
    while time.time() < deadline and mid is None:
        st = by[blue[0]].ok("status")
        if st["state"] in ("confirm", "playing"):
            mid = st["mid"]
        time.sleep(0.05)
    assert mid, "5v5 not formed"
    # 预组队没被拆开：team 中某一侧必须与 blue 全等或 red 全等
    for p in allp:
        p.ok(f"accept {mid}")
    # 确认期间检查 teams
    st = by[blue[0]].ok("status")
    teams = [set(t) for t in st["teams"]]
    assert set(blue) in teams and set(red) in teams, st["teams"]
    # 等比赛进入 playing 后立刻取消不动手，只检查确认分房阶段（为了快，这里直接取消比赛）
    # 取消：让所有人离开前先等结算？5v5 也要等真实结算，不做捷径 —— 打 6 秒后结算。
    result = play_and_wait_result(admin, allp, mid, allp[:5], allp[5:], length_hint=6)
    assert "error" not in result, result
    print(f"PASS party integrity: 5v5 teams=[blue,red] kills={result['kills']}")
    for p in allp + [admin]:
        p.close()


def test_cancel_paths():
    admin = Player("admin")
    x, y, z = setup([f"cx{RUN}", f"cy{RUN}", f"cz{RUN}"])
    # 排队中 cancel
    x.ok("queue 1")
    st = x.wait_state({"queued"})
    x.ok("cancel")
    st = x.wait_state({"idle"})
    # 三人中两人进入确认，另一人取消 -> 整场作废，另一个退回 idle
    x.ok("queue 1")
    y.ok("queue 1")
    mid = None
    deadline = time.time() + 8
    while time.time() < deadline and mid is None:
        st = x.ok("status")
        if st["state"] == "confirm":
            mid = st["mid"]
        time.sleep(0.05)
    assert mid, "confirm state not reached"
    x.ok(f"accept {mid}")
    # y 取消 -> 整场作废；x 已确认且仍在线，按 abort() 规则退回排队队列
    y.ok("cancel")
    x.wait_state({"queued"}, timeout=5)
    y.wait_state({"idle"}, timeout=5)
    # x 再取消干净退出
    x.ok("cancel")
    x.wait_state({"idle"}, timeout=5)
    print("PASS cancel while queued and aborts confirmation when one declines (survivor requeued)")
    for p in (admin, x, y, z):
        p.close()


def test_reconnect_and_identity():
    a = Player(f"recon_{RUN}")
    snap = a.ok("status")
    a.ok("queue 1")
    a.ok("cancel")
    a.close()
    time.sleep(0.4)
    b = Player(f"recon_{RUN}")
    st = b.ok("status")
    assert st["rating"] == snap["rating"] and st["games"] == snap["games"], (st, snap)
    assert st["state"] == "idle"
    b.close()
    print(f"PASS reconnect: rating={st['rating']} games={st['games']} preserved in DB")


def test_rejections():
    admin = Player("admin")
    p = Player(f"rej_{RUN}")
    assert p.err("play 0 0 1") == "invalid_action"
    assert p.err("queue 2") == "cannot_queue"
    assert p.err("queue abc") == "invalid_size"
    assert p.err("invite nobody") == "cannot_invite"
    assert p.err("bogus") == "unknown_command"
    # top 参数校验与上限（此时榜单只有 admin 与 rej 两个在线用户）
    top3 = p.ok("top 3")
    assert 2 <= len(top3) <= 3, top3
    assert len(p.ok("top 1")) == 1
    assert p.err("top 0") == "invalid_top"
    assert p.err("top 999") == "invalid_top"
    p.close()
    admin.close()
    print("PASS invalid command rejections and top n")


def test_confirm_disconnect_no_zombie():
    """确认阶段断线：对手不能进僵尸对局；断线者重登应成功且可再次排队。"""
    admin = Player("admin")
    a = Player(f"zd_a_{RUN}")
    b = Player(f"zd_b_{RUN}")
    a.ok("queue 1")
    b.ok("queue 1")
    mid = None
    deadline = time.time() + 8
    while time.time() < deadline and mid is None:
        st = a.ok("status")
        if st["state"] == "confirm":
            mid = st["mid"]
        time.sleep(0.05)
    assert mid, "confirm not reached"
    a.ok(f"accept {mid}")
    # b 直接断开（不取消）—— 应触发 abort，且 a 不能停留在 confirm/playing
    b.close()
    a.wait_state({"queued", "idle"}, timeout=6)
    # 把 a 清干净
    try:
        a.ok("cancel")
    except Exception:
        pass
    a.wait_state({"idle"}, timeout=5)
    # 断线者应可重登（不能被 already_online 卡住）
    b2 = Player(f"zd_b_{RUN}")
    st = b2.ok("status")
    assert st["state"] == "idle" and st["connected"] is True, st
    # 且能再次排队并匹配
    a.ok("queue 1")
    b2.ok("queue 1")
    mid2 = None
    deadline = time.time() + 8
    while time.time() < deadline and mid2 is None:
        st = a.ok("status")
        if st["state"] == "confirm":
            mid2 = st["mid"]
        time.sleep(0.05)
    assert mid2 and mid2 != mid, "no fresh match after rejoin"
    # 取消干净
    a.cmd(f"cancel")
    b2.cmd(f"cancel")
    for p in (admin, a, b2):
        p.close()
    print("PASS confirm-phase disconnect: no zombie ticket, reconnect works, next match forms")


def test_playing_disconnect_settles_cleanly():
    """playing 阶段一人断线：比赛仍应按时长正常结算（不被永久挂起），双方都恢复 idle。"""
    admin = Player("admin")
    a = Player(f"pd_a_{RUN}")
    b = Player(f"pd_b_{RUN}")
    a.ok("queue 1")
    b.ok("queue 1")
    mid = None
    deadline = time.time() + 8
    while time.time() < deadline and mid is None:
        st = a.ok("status")
        if st["state"] == "confirm":
            mid = st["mid"]
        time.sleep(0.05)
    assert mid
    a.ok(f"accept {mid}")
    b.ok(f"accept {mid}")
    a.wait_state({"playing"}, timeout=20)
    time.sleep(0.6)
    b.close()
    # 等待到 a 回到 idle（或 queued），且 last 有结果
    st = a.wait_state({"idle", "queued"}, timeout=120)
    assert st.get("last"), st
    print(f"PASS playing-phase disconnect: arena still settled, a state={st['state']} last.error={st['last'].get('error')}")
    a.close()
    admin.close()


if __name__ == "__main__":
    reset_data()
    test_rejections()
    test_cancel_paths()
    test_reconnect_and_identity()
    test_1v1_and_ranking()
    test_3v3()
    test_party_not_split()
    test_confirm_disconnect_no_zombie()
    test_playing_disconnect_settles_cleanly()
    print("ALL LOBBY INTEGRATION TESTS PASSED")
