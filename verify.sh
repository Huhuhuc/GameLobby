#!/bin/sh
# GameLobby 一键验收（Linux/WSL/Git Bash）：算法单测 -> 全流程集成 -> 对账 -> 并发压测。
#
# 用法：
#   docker compose -p glabtest up -d          # 先起栈
#   sh verify.sh                              # 默认：算法 + 集成 + 对账
#   sh verify.sh --load                       # 额外跑 20 客户端并发排队压测（需短 BATTLE_SECONDS）
#
# 注意：压测把对局时长设短（BATTLE_SECONDS=5）并放宽排队超时（QUEUE_SECONDS=300），
# 否则 20+ 客户端排队超过默认 90s 会被按规则踢出队列，压测会“看起来失败”。
set -eu
cd "$(dirname "$0")"
PROJECT=glabtest
IMAGE="${LOBBY_IMAGE:-gamelobby-verify:latest}"
export LOBBY_IMAGE="$IMAGE"

run_check() {
  docker compose --profile test -p "$PROJECT" run --rm --no-deps check "$@"
}

echo "== algorithm tests (C++ matcher + Elo, inside lobby container with /tmp/matcher.so) =="
docker compose -p "$PROJECT" exec -T lobby python3 -u tests/algorithm.py

echo "== end-to-end integration tests (Moon -> lobby -> GameNet -> MySQL/Redis) =="
docker compose --profile test -p "$PROJECT" run --rm check python3 -u tests/integration.py

echo "== reconciliation: MySQL players == Redis leaderboard =="
run_check python3 -u tests/verify_result.py

if [ "${1:-}" = "--load" ]; then
  echo "== load test: restart lobby with BATTLE_SECONDS=5 QUEUE_SECONDS=300 =="
  export BATTLE_SECONDS=5
  export QUEUE_SECONDS=300
  docker compose -p "$PROJECT" up -d --force-recreate lobby >/dev/null
  sleep 8
  docker compose -p "$PROJECT" up -d --force-recreate moon >/dev/null
  sleep 4
  run_check python3 -u tests/load_queue.py --clients 20 --rounds 1 --battle 2
  echo "== restore default env =="
  unset BATTLE_SECONDS QUEUE_SECONDS
  docker compose -p "$PROJECT" up -d --force-recreate lobby >/dev/null
  sleep 8
  docker compose -p "$PROJECT" up -d --force-recreate moon >/dev/null
fi
echo "ALL VERIFICATION PASSED"
