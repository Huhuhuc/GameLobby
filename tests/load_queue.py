r"""并发排队压测：N 个客户端同时登录并排队（1v1），确认，入场，快速打完，直到每人完成 rounds 场。

用途：验证大厅在并发下没有状态错乱（重复匹配、僵尸票据、卡死），并输出吞吐/时延。
用法（容器内）：
    python3 tests/load_queue.py [--clients 20] [--rounds 1] [--battle 3]
前置：compose 已 up（mysql/redis/lobby/moon 健康）。

配对注意事项：每场只消化 2 个 1v1 客户端且并发上限 CAPACITY（默认 4）。先完成的人
继续排队作为别人的对手，直到所有客户端都完成 rounds 场后才统一退出，避免“没人可配”。
"""
import argparse
import json
import os
import socket
import threading
import time

URL = os.getenv("LOBBY_URL", "127.0.0.1:8889")
HOST, PORT = URL.split(":")[0], int(URL.split(":")[1])
RUN = str(int(time.time()))[-5:]


class C:
    def __init__(self, name):
        self.name = name
        self.s = socket.create_connection((HOST, PORT), timeout=15)
        self.f = self.s.makefile("rwb", buffering=0)
        assert self.cmd("login " + name)["ok"]

    def cmd(self, line):
        self.f.write((line + "\n").encode())
        raw = self.f.readline()
        if not raw:
            raise ConnectionError("closed")
        return json.loads(raw)

    def ok(self, line):
        r = self.cmd(line)
        assert r["ok"], (self.name, line, r)
        return r["data"]

    def close(self):
        try:
            self.f.close()
            self.s.close()
        except OSError:
            pass


class Shared:
    def __init__(self, expected=0):
        self.lock = threading.Lock()
        self.settled = 0          # 总完成场次
        self.expected = expected
        self.errors = []
        self.done_flag = threading.Event()
        self.last_state = {}      # client -> (state, mid, last_ok)
        self.history = {}         # client -> list of states


def worker(c, rounds, battle, shared):
    my_done = 0
    seen_playing = False
    deadline = time.time() + 240
    error = None
    try:
        while not shared.done_flag.is_set() and time.time() < deadline:
            st = c.ok("status")
            if st["state"] == "idle":
                # 已达标者继续排队当陪练；全员达标才退出。
                c.ok("queue 1")
            while not shared.done_flag.is_set() and time.time() < deadline:
                time.sleep(0.12)
                st = c.ok("status")
                state = st["state"]
                h = shared.history.setdefault(c.name, [])
                if not h or h[-1] != state:
                    h.append(state)
                shared.last_state[c.name] = (state, st.get("mid"), bool(st.get("last")))
                if state == "confirm" and st.get("mid"):
                    try:
                        c.ok(f"accept {st['mid']}")
                    except Exception:  # noqa: BLE001
                        pass
                elif state == "playing" and st.get("mid"):
                    seen_playing = True
                    t0 = time.time()
                    while time.time() - t0 < battle:
                        try:
                            c.cmd("play 0 0 1")
                        except Exception:  # noqa: BLE001
                            pass
                        time.sleep(0.3)
                elif state == "idle" and st.get("last") and not st.get("mid") and my_done < rounds:
                    if "error" in st["last"]:
                        error = f"settlement error: {st['last']}"
                        with shared.lock:
                            shared.errors.append(f"{c.name}: {error}")
                        return
                    my_done += 1
                    with shared.lock:
                        shared.settled += 1
                        # 达标者留在队列当陪练，直到所有人达标。
                        if shared.settled >= shared.expected:
                            shared.done_flag.set()
                    break
    except Exception as e:  # noqa: BLE001
        with shared.lock:
            shared.errors.append(f"{c.name}: {e!r}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--clients", type=int, default=20)
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--battle", type=float, default=3)
    ap.add_argument("--trace", action="store_true")
    args = ap.parse_args()

    shared = Shared(expected=args.clients * args.rounds)
    cs = [C(f"load_{RUN}_{i}") for i in range(args.clients)]

    def run(c):
        worker(c, args.rounds, args.battle, shared)

    threads = [threading.Thread(target=run, args=(c,), daemon=True) for c in cs]
    t0 = time.time()
    for t in threads:
        t.start()
    # 所有客户端达标后再统一退出（已由 done_flag 控制），否则超时。
    for t in threads:
        t.join(timeout=300)
    elapsed = time.time() - t0
    shared.done_flag.set()
    settled = shared.settled
    errors = shared.errors
    print(f"clients={args.clients} rounds={args.rounds} elapsed={elapsed:.1f}s settled={settled} "
          f"expected={args.clients * args.rounds} errors={len(errors)}")
    for e in errors[:10]:
        print("ERR", e)
    if args.trace and settled < args.clients * args.rounds:
        for name, hist in shared.history.items():
            if len(hist) < 3 or "settled" not in hist:
                print("HIST", name, "->".join(hist), shared.last_state.get(name))
    for c in cs:
        c.close()
    ok = settled == args.clients * args.rounds and not errors
    print("PASS load" if ok else "FAIL load")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
