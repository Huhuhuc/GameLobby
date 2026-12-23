#include <algorithm>
#include <cmath>
#include <vector>

// Queue is oldest first. Each ticket is indivisible. Codes: 0 waiting, 1 blue, 2 red.
struct Ticket { int size, total, age_ms; };
extern "C" int select_teams(const Ticket* q, int n, int seats, int* out, int fifo) {
    if (!q || !out || n < 2 || seats < 1 || seats > 5) return 0;
    std::fill(out,out+n,0);
    // Keep the search bounded even when many players queue at once.
    for (int anchor=0; anchor<n-1 && anchor<16; ++anchor) {
        std::vector<int> pool{anchor};
        auto window=[](int age){return std::min(600,60+30*(age/2000));};
        for (int i=anchor+1; i<n; ++i) {
            int gap=std::abs(q[anchor].total/q[anchor].size-q[i].total/q[i].size);
            if (fifo || gap <= std::min(window(q[i].age_ms),window(q[anchor].age_ms)))
                pool.push_back(i);
            if (pool.size()==12) break;
        }
        std::vector<int> side(pool.size(),0), best;
        int min_cost=1000000000;
        side[0]=1;
        auto search=[&](auto&& self,int i,int a,int b,int diff,int skipped)->void {
            if (a==seats && b==seats) {
                int cost=std::abs(diff)*10+skipped;
                if (cost<min_cost) {min_cost=cost;best=side;}
                return;
            }
            if (i==int(pool.size()) || min_cost==0 || (fifo && !best.empty())) return;
            auto t=q[pool[i]];
            if (a+t.size<=seats) {
                side[i]=1;
                self(self,i+1,a+t.size,b,diff+t.total,skipped);
            }
            if (b+t.size<=seats) {
                side[i]=2;
                self(self,i+1,a,b+t.size,diff-t.total,skipped);
            }
            side[i]=0;
            self(self,i+1,a,b,diff,skipped+1);
        };
        search(search,1,q[anchor].size,0,q[anchor].total,0);
        if (!best.empty()) {
            for (unsigned i=0;i<pool.size();++i) out[pool[i]]=best[i];
            return 1;
        }
    }
    return 0;
}

// Team-vs-team winner: result 2 = average wins, 0 = average loses, 1 = draw.
extern "C" int elo_delta(int average, int opponent, int result) {
    double expected=1.0/(1.0+std::pow(10.0,(opponent-average)/400.0));
    return int(std::round(32*(result/2.0-expected)));
}

// Per-player Elo against the opposing team's average rating.
// rating/opponent are ints; result uses the same 2/1/0 encoding as elo_delta.
// A high-rated player on a weak team gains/wins less than a low-rated
// team-mate: every player is rated against the opposing side, not against
// the combined average (which would shift everyone on a team by the same amount).
extern "C" int elo_individual(int rating, int opponent, int result) {
    double expected=1.0/(1.0+std::pow(10.0,(opponent-rating)/400.0));
    // K = 32, with a floor of 1 point movement on a decided game so a very
    // strong favourite still gains something positive.
    int d = int(std::round(32*(result/2.0-expected)));
    if (result==2 && d<1) d=1;
    if (result==0 && d>-1) d=-1;
    return d;
}
