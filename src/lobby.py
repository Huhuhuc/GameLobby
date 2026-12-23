"""One event loop owns all party and ticket state. SQL runs off the loop."""
import asyncio as aio
import json
import os
import re
import time
import uuid
import traceback
from arena import Arena
from matching import select,lib
from store import Store

now=time.monotonic
CONFIRM=float(os.getenv("CONFIRM_SECONDS",8))
LENGTH=float(os.getenv("BATTLE_SECONDS",45))
CAPACITY=int(os.getenv("CAPACITY",4))
WAIT=float(os.getenv("QUEUE_SECONDS",90))

class Lobby:
    def __init__(self):
        self.users={}
        self.invites={}
        self.queue=[]
        self.games={}
        self.store=Store()
        self.sql=aio.Lock()

    async def db(self,fn,*args):
        async with self.sql:
            return await aio.to_thread(fn,*args)

    def party(self,name):
        return self.users[name]["party"]

    def idle(self,group):
        return all(self.users[n]["state"]=="idle" for n in group)

    def mark(self,group,state,mid=None):
        for name in group:
            u=self.users.get(name)
            if u is not None:
                u.update(state=state,mid=mid)

    def online(self,name):
        u=self.users.get(name)
        return u is not None and u["connected"]

    def restore(self,ticket):
        # 重新排队只对有连接的队员成立；断线的队员不应变成僵尸票据。
        if any(not self.online(n) for n in ticket["members"]):
            self.mark(ticket["members"],"idle")
            return
        self.queue.append(ticket)
        self.mark(ticket["members"],"queued")
        self.queue.sort(key=lambda t:t["since"])

    def abort(self,g,exclude):
        self.games.pop(g["id"],None)
        for t in g["tickets"]:
            if set(t["members"]) & exclude:
                self.mark(t["members"],"idle")
            else: self.restore(t)
        # 被排除（断线）的玩家若处于空闲态则立刻清理出在线表，允许重登。
        for n in exclude:
            u=self.users.get(n)
            if u is not None and not u["connected"] and u["state"]=="idle":
                try: self.leave(n)
                except ValueError: pass
                self.users.pop(n,None)

    def evict_offline(self):
        """清除所有已断线的空闲玩家，释放用户名占用，允许重登。"""
        for name in [n for n,u in self.users.items() if not u["connected"] and u["state"]=="idle"]:
            self.leave(name)
            del self.users[name]

    def cancel(self,name):
        u=self.users[name]
        if u["state"]=="queued":
            self.queue.remove(next(t for t in self.queue if name in t["members"]))
            self.mark(u["party"],"idle")
        elif u["state"]=="confirm":
            self.abort(self.games[u["mid"]],{name})
        else: raise ValueError("not_cancellable")

    def leave(self,name):
        group=self.party(name)
        if not self.idle(group): raise ValueError("party_busy")
        group.remove(name)
        self.users[name]["party"]=[name]
        self.invites={k:v for k,v in self.invites.items() if name not in (k,v[0])}

    def disconnect(self,name):
        if not name or name not in self.users: return
        u=self.users[name]
        u["connected"]=False
        if u["state"] in ("queued","confirm"): self.cancel(name)
        # 处于 playing/allocating/settling 的玩家必须留在表里（arena 仍在引用），
        # 等 battle() 的 finally 再清理；这里只处理已经落到 idle 的情况。
        if u["state"]=="idle":
            try: self.leave(name)
            except ValueError: pass
            self.users.pop(name,None)
        # confirm 取消之后可能被 abort() 改回 idle：再清一次。
        elif u["state"]=="idle": self.users.pop(name,None)
        # 注意：playing/allocating 时保留，等 battle() 的 finally 里调用本函数收尾。

    def schedule(self):
        for g in list(self.games.values()):
            if g["phase"]=="confirm" and now()>=g["deadline"]:
                # 超时未确认者视为拒绝：整局作废；有连接者按 restore 规则恢复（回到队列），断线者清理。
                self.abort(g,set(g["all"])-g["yes"])
        for t in list(self.queue):
            if now()-t["since"]>=WAIT:
                self.queue.remove(t)
                self.mark(t["members"],"idle")
        # 清理队列中因断线而不再有效的票据（防止僵尸队员入局）。
        for t in list(self.queue):
            if any(self.users.get(n) is None or not self.users[n]["connected"] for n in t["members"]):
                self.queue.remove(t)
                self.mark(t["members"],"idle")
        self.evict_offline()
        for size in dict.fromkeys(t["size"] for t in self.queue):
            if len(self.games)>=CAPACITY: break
            teams=select([t for t in self.queue if t["size"]==size],size,now())
            if not teams: continue
            tickets=sum(teams,[])
            for t in tickets: self.queue.remove(t)
            members=[sum((t["members"] for t in side),[]) for side in teams]
            mid=uuid.uuid4().hex
            g=dict(id=mid,teams=members,all=sum(members,[]),yes=set(),phase="confirm",
                   deadline=now()+CONFIRM,tickets=tickets)
            self.games[mid]=g
            self.mark(g["all"],"confirm",mid)

    async def tick(self):
        n = 0
        while True:
            self.schedule()
            n += 1
            # 低频可观测性：每 50 个调度周期（约 5 秒）打一行关键计数，便于压测/排查。
            if n % 50 == 0 and os.getenv("LOBBY_METRICS", "1") != "0":
                print(f"metrics users={len(self.users)} queue={len(self.queue)} "
                      f"games={len(self.games)} invites={len(self.invites)}", flush=True)
            await aio.sleep(.1)

    def phase(self,g,phase):
        g["phase"]=phase
        self.mark(g["all"],phase,g["id"])

    async def battle(self,g):
        names=g["all"]
        arena=Arena(g["id"],g["teams"])
        try:
            await aio.wait_for(arena.start(),5)
            if not all(self.users.get(n) is not None and self.users[n]["connected"] for n in names):
                raise RuntimeError("disconnect during allocation")
        except Exception:
            traceback.print_exc()
            await arena.close()
            missing={n for n in names if n not in self.users or not self.users[n]["connected"]}
            self.abort(g,missing)
            return
        g["arena"]=arena
        g["deadline"]=now()+LENGTH
        self.phase(g,"playing")
        result={"id":g["id"],"error":"arena_failed"}
        try:
            await aio.sleep(LENGTH)
            self.phase(g,"settling")
            kills=await arena.result()
            outcome=2 if kills[0]>kills[1] else 0 if kills[0]<kills[1] else 1
            # outcome: 2=team0 win, 0=team1 win, 1=draw. receipt winner uses 0=draw,1=team0,2=team1.
            winner={2:1,0:2,1:0}[outcome]
            # 个人 Elo：每名玩家拿自己的 rating 对比“对手队伍平均分”，而不是全队同一个 delta。
            # 这样强队里的弱玩家会涨得多、弱队里的强玩家跌得少，长期收敛更合理。
            team_avg=[round(sum(self.users[n]["rating"] for n in team)/len(team)) for team in g["teams"]]
            team0=set(g["teams"][0])
            changes={}
            for n in names:
                rating=self.users[n]["rating"]
                if n in team0:
                    changes[n]=lib.elo_individual(rating,team_avg[1],outcome)
                else:
                    # 第二队：以“第二队视角”的 outcome 计算（交换 2/0）
                    swapped=2 if outcome==0 else 0 if outcome==2 else 1
                    changes[n]=lib.elo_individual(rating,team_avg[0],swapped)
            # 兜底：同队总体必须方向一致（个别极端评分可能出现低分玩家在输局仍 +0，但不该 -16 反转）。
            # 若第一队赢（outcome==2），则 team0 每人 >=0、team1 每人 <=0；平局时允许各 ±。
            if outcome in (0,2):
                winner_team=team0 if outcome==2 else (set(names)-team0)
                for n in winner_team: changes[n]=max(changes[n],1)
                for n in set(names)-winner_team: changes[n]=min(changes[n],-1)
            receipt=dict(id=g["id"],teams=g["teams"],winner=winner,kills=kills,changes=changes)
            payload=json.dumps(receipt)
            # Retry the same match ID. A committed result never increments ratings twice.
            for delay in (0,.2,1,2):
                await aio.sleep(delay)
                try:
                    await self.db(self.store.settle,g["id"],winner,changes,payload)
                    break
                except Exception:
                    if delay==2: raise
            for n in names:
                u=self.users[n]
                u["rating"]=max(0,u["rating"]+changes[n])
                u["games"]+=1
            result=receipt
        except Exception:
            traceback.print_exc()
            result={"id":g["id"],"error":"settlement_unverified"}
        finally:
            await arena.close()
            self.games.pop(g["id"],None)
            self.mark(names,"idle")
            for n in names:
                u=self.users.get(n)
                if u is None: continue
                u["last"]=result
            # 断线玩家在结算后清出在线表；仍在线者保持 idle。
            for n in list(names):
                if self.users.get(n) is not None and not self.users[n]["connected"]:
                    self.disconnect(n)

    async def login(self,name):
        if not re.fullmatch("[a-zA-Z0-9_]{1,24}",name): raise ValueError("invalid_name")
        if name in self.users: raise ValueError("already_online")
        rating,games=await self.db(self.store.login,name)
        if name in self.users: raise ValueError("already_online")
        self.users[name]=dict(state="idle",party=[name],rating=rating,games=games,
                              mid=None,connected=True,last=None)

    def status(self,name):
        u=self.users[name]
        info=dict(u)
        if u["mid"] and u["mid"] in self.games:
            g=self.games[u["mid"]]
            info.update(teams=g["teams"],confirmed=len(g["yes"]),
                        remaining=round(max(0,g["deadline"]-now()),2))
            if u["state"]=="playing" and "arena" in g:
                info["entities"]=g["arena"].view
        return info

    async def command(self,name,line):
        u=self.users[name]
        party=u["party"]
        args=line.split()
        if not args: raise ValueError("empty")
        op,*arg=args
        if op=="top":
            if len(arg)==1:
                try: n=int(arg[0])
                except ValueError: raise ValueError("invalid_top")
                if not 1<=n<=50: raise ValueError("invalid_top")
                return await self.db(self.store.top,n)
            if arg: raise ValueError("invalid_top")
            return await self.db(self.store.top)
        if op=="invite" and len(arg)==1:
            target=arg[0]
            if target==name or target not in self.users or party[0]!=name or not self.idle(party):
                raise ValueError("cannot_invite")
            if len(party)>=5: raise ValueError("party_full")
            # 覆盖式邀请：每个受影响玩家只保留最新一条邀请。
            self.invites[target]=(name,now()+30)
        elif op=="join" and len(arg)==1:
            leader=arg[0]
            who,until=self.invites.get(name,(None,0))
            if who!=leader or now()>=until or leader not in self.users: raise ValueError("no_invite")
            dest=self.party(leader)
            if party!=[name] or not self.idle(party+dest) or dest[0]!=leader or len(dest)>=5:
                raise ValueError("cannot_join")
            dest.append(name)
            u["party"]=dest
            del self.invites[name]
        elif op=="leave": self.leave(name)
        elif op=="queue" and len(arg)==1:
            try: size=int(arg[0])
            except ValueError: raise ValueError("invalid_size")
            if not self.idle(party) or name!=party[0] or size not in (1,3,5) or len(party)>size:
                raise ValueError("cannot_queue")
            self.restore(dict(size=size,members=list(party),since=now(),
                              total=sum(self.users[n]["rating"] for n in party)))
        elif op=="cancel": self.cancel(name)
        elif op=="accept" and len(arg)==1:
            if u["state"]!="confirm" or u["mid"]!=arg[0]: raise ValueError("expired")
            g=self.games[u["mid"]]
            if now()>=g["deadline"]: raise ValueError("expired")
            g["yes"].add(name)
            if len(g["yes"])==len(g["all"]) and g["phase"]=="confirm":
                self.phase(g,"allocating")
                aio.create_task(self.battle(g))
        elif op=="play" and len(arg)==3:
            x,y,skill=map(int,arg)
            if u["state"]!="playing" or abs(x)>1 or abs(y)>1 or skill not in (-1,0,1,2,3):
                raise ValueError("invalid_action")
            self.games[u["mid"]]["arena"].play(name,x,y,skill)
        elif op!="status": raise ValueError("unknown_command")
        return self.status(name)

    async def handle(self,r,w):
        name=None
        try:
            while True:
                try:
                    raw=await r.readline()
                except ValueError:
                    # 行过长（超过 StreamReader limit，或超长无换行）：回错误并断开。
                    w.write(b'{"ok":false,"error":"line_too_long"}\n')
                    await w.drain()
                    break
                if not raw: break
                try:
                    line=raw.decode().rstrip("\r\n").strip()
                    if name is None:
                        if not line.startswith("login "): raise ValueError("login_first")
                        await self.login(line[6:])
                        name=line[6:]
                        data=self.status(name)
                    else: data=await self.command(name,line)
                    result={"ok":True,"data":data}
                except ValueError as exc:
                    # 清理一下：如果登录失败可能未设置 name，无副作用。
                    result={"ok":False,"error":str(exc)}
                except Exception:
                    traceback.print_exc()
                    result={"ok":False,"error":"backend_error"}
                w.write(json.dumps(result).encode()+b"\n")
                await w.drain()
        finally:
            self.disconnect(name)
            try: w.close()
            except Exception: pass

async def main():
    lobby=Lobby()
    server=await aio.start_server(lobby.handle,"127.0.0.1",8890,limit=2048)
    print("GameLobby ready",flush=True)
    await aio.gather(server.serve_forever(),lobby.tick())

if __name__=="__main__": aio.run(main())

