r"""对账校验（结果核验）：比较 MySQL 的权威数据与 Redis 榜单缓存，输出一致性报告。

用途：
  * 作为验收的一部分，确认“查榜”读到的 Redis 榜单与数据库 players 表一致；
  * 也可作为运维巡检脚本：`docker compose -p glabtest run --rm check python3 -u tests/verify_result.py`
退出码 0 = 一致；1 = 不一致（打印差异明细）。
"""
import os
import sys

import pymysql
import redis


def main():
    cfg = dict(host="mysql", user="lobby", password=os.environ["MYSQL_PASSWORD"],
               database="lobby", connect_timeout=3)
    with pymysql.connect(**cfg) as db, db.cursor() as cur:
        cur.execute("SELECT name,rating,games FROM players ORDER BY rating DESC,name")
        rows = cur.fetchall()
        cur.execute("SELECT COUNT(*) FROM results")
        results = cur.fetchone()[0]
    board = redis.Redis(host="redis", decode_responses=True).zrevrange("season:1", 0, -1, withscores=True)
    dbmap = {n: float(r) for n, r, _ in rows}
    rmap = {n: float(s) for n, s in board}

    errors = []
    if len(dbmap) != len(rmap):
        errors.append(f"count mismatch: mysql={len(dbmap)} redis={len(rmap)}")
    for n, r in dbmap.items():
        if rmap.get(n) != r:
            errors.append(f"{n}: mysql={r} redis={rmap.get(n)}")
    for n in rmap:
        if n not in dbmap:
            errors.append(f"{n}: in redis but not mysql")
    players = len(rows)
    total_games = sum(g for _, _, g in rows)
    print(f"verify: players={players} results={results} leaderboard={len(rmap)} total_games_recorded={total_games}")
    print(f"top3: {board[:3]}")
    if errors:
        print("MISMATCH:")
        for e in errors[:20]:
            print(" ", e)
        return 1
    print("OK: mysql players == redis leaderboard")
    return 0


if __name__ == "__main__":
    sys.exit(main())
