from matching import select,lib
from random import Random
from statistics import mean
from math import ceil

def entry(i,mmr=1000,n=1):
    return dict(members=list(range(i,i+n)),since=0,total=mmr*n)

def benchmark(fifo):
    rng=Random(42)
    queue=[]
    gaps=[]
    waits=[]
    expired=0
    for i in range(800):
        t=i*.15
        if i<600:
            ticket=entry(i,rng.randint(700,1600))
            ticket["since"]=t
            queue.append(ticket)
        while queue and t-queue[0]["since"]>=30:
            queue.pop(0)
            expired+=1
        pair=select(queue,1,t,fifo)
        if pair:
            a,b=pair[0][0],pair[1][0]
            gaps.append(abs(a["total"]-b["total"]))
            for p in (a,b):
                waits.append(t-p["since"])
                queue.remove(p)
    assert len(waits)+expired+len(queue)==600
    print("FIFO" if fifo else "MMR",len(gaps),"matches, mean gap",round(mean(gaps),1),
          "P95 wait",round(sorted(waits)[ceil(len(waits)*.95)-1],2),"s, timeouts",expired)

if __name__=="__main__":
    q=[entry(1),entry(2,1120)]
    assert not select(q,1,0) and select(q,1,4)
    # 团队平均 Elo 仍保留（文档/兼容），但排位结算走个人 Elo：
    assert lib.elo_delta(1000,1000,2)==16 and lib.elo_delta(1000,1000,0)==-16
    # 个人 Elo：同分对局 = ±16；高分者赢弱旅加得少、输给弱旅掉得多。
    assert lib.elo_individual(1000,1000,2)==16 and lib.elo_individual(1000,1000,0)==-16
    assert lib.elo_individual(1200,1000,2) < lib.elo_individual(1000,1000,2)
    assert lib.elo_individual(1000,1200,0) > -16  # 弱旅惜败跌得少
    assert lib.elo_individual(1200,1000,0) < -16  # 强队爆冷跌得多
    # 平局：强者小幅掉分、弱者小幅涨分，且方向相反、绝对值小于决胜场（K=32 时约 ±8）。
    d_hi=lib.elo_individual(1200,1000,1); d_lo=lib.elo_individual(1000,1200,1)
    assert d_hi<0 and d_lo>0 and abs(d_hi)<=16 and abs(d_lo)<=16 and d_hi==-d_lo, (d_hi,d_lo)
    # 平局没人净得满 16：和决胜场的 16 相比更小。
    assert abs(d_hi)<16 and abs(d_lo)<16, (d_hi,d_lo)
    # 同一队内“个人 vs 对手均分”：蓝均 1000 赢红均 1000 时，1200 分玩家加得比 1000 少、800 分加得多。
    g_hi=lib.elo_individual(1200,1000,2); g_mid=lib.elo_individual(1000,1000,2); g_lo=lib.elo_individual(800,1000,2)
    assert g_hi < g_mid < g_lo and g_mid==16, (g_hi,g_mid,g_lo)
    # 弱旅爆冷：1000 分对红均 1200 赢，加得比常规 16 多。
    assert lib.elo_individual(1000,1200,2) > 16
    # 极端保证：赢局至少 +1，输局至少 -1（不会出现胜者 0/-1 的逆符号）。
    assert lib.elo_individual(3000,1000,2)==1 and lib.elo_individual(3000,1000,0)<=-1
    for n in (1,3,5):
        q=[entry(i*10,1000,k) for i,k in enumerate([n,n] if n==1 else [n-1,1,n])]
        teams=select(q,n,1)
        assert all(sum(len(t["members"]) for t in team)==n for team in teams)
        assert len(set(t["members"][0] for t in sum(teams,[])))==len(q)
    benchmark(True)
    benchmark(False)
    print("PASS C++ matcher, personal Elo and party integrity")
