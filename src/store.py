import os
import pymysql
import redis

class Store:
    def __init__(self):
        self.cfg=dict(host="mysql",user="lobby",password=os.environ["MYSQL_PASSWORD"],
                      database="lobby",connect_timeout=3,read_timeout=4,write_timeout=4)
        self.cache=redis.Redis(host="redis",decode_responses=True,socket_timeout=2)
        with pymysql.connect(**self.cfg) as db, db.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS players (
                name VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
                rating INT NOT NULL DEFAULT 1000, games INT NOT NULL DEFAULT 0)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS results (
                match_id CHAR(32) PRIMARY KEY, winner INT NOT NULL, payload JSON NOT NULL)""")
            db.commit()
        self.rebuild()

    def rebuild(self):
        with pymysql.connect(**self.cfg) as db, db.cursor() as cur:
            cur.execute("SELECT name,rating FROM players")
            players=dict(cur.fetchall())
        with self.cache.pipeline(transaction=True) as tx:
            tx.delete("season:1")
            if players: tx.zadd("season:1",players)
            tx.execute()

    def login(self,name):
        with pymysql.connect(**self.cfg) as db, db.cursor() as cur:
            cur.execute("INSERT IGNORE INTO players(name) VALUES (%s)",(name,))
            cur.execute("SELECT rating,games FROM players WHERE name=%s",(name,))
            rating,games=cur.fetchone()
            db.commit()
        self.cache.zadd("season:1",{name:rating})
        return rating,games

    def settle(self,mid,winner,changes,payload):
        with pymysql.connect(**self.cfg) as db, db.cursor() as cur:
            cur.execute("INSERT INTO results VALUES (%s,%s,%s) ON DUPLICATE KEY UPDATE match_id=match_id",
                        (mid,winner,payload))
            fresh=cur.rowcount==1
            if fresh:
                for name in sorted(changes):
                    cur.execute("UPDATE players SET rating=GREATEST(0,rating+%s),games=games+1 WHERE name=%s",
                                (changes[name],name))
                    if cur.rowcount!=1: raise RuntimeError("unknown player")
            db.commit()
        self.rebuild()
        return fresh

    def top(self,n=10):
        """前 n 名；返回 [(name, rating)]（floats 会被 JSON 序列化成数字）。"""
        return self.cache.zrevrange("season:1",0,max(0,n-1),withscores=True)

