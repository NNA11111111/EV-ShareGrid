#!/usr/bin/env sh
# Chạy test Python (backend + AI Engine) trong Docker, kèm PostgreSQL/PostGIS thật.
#
#   scripts/test.sh                      # backend + ai
#   scripts/test.sh backend [pytest args] # chỉ backend, ví dụ: backend backend/tests/test_db_harness.py -q
#   scripts/test.sh ai [pytest args]
#
# Tên project compose suy từ thư mục repo/worktree (ghi đè bằng EVSG_TEST_PROJECT),
# không publish cổng nên nhiều worktree chạy song song được.
set -u

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$root" || exit 2

target=${1:-all}
[ $# -gt 0 ] && shift
case "$target" in
  all | backend | ai) ;;
  *) echo "Cách dùng: scripts/test.sh [all|backend|ai] [pytest args...]" >&2; exit 2 ;;
esac
if [ "$target" = all ] && [ $# -gt 0 ]; then
  echo "Tham số pytest chỉ dùng với 'backend' hoặc 'ai'." >&2
  exit 2
fi

default_project="evsg-test-$(basename "$root" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9_\n-' '-')"
project=${EVSG_TEST_PROJECT:-$default_project}

compose() {
  docker compose -p "$project" -f docker-compose.test.yml "$@"
}

cleanup() {
  compose down -v --remove-orphans >/dev/null 2>&1
}
trap cleanup EXIT INT TERM

services=""
[ "$target" != ai ] && services="$services backend-tests"
[ "$target" != backend ] && services="$services ai-tests"
# backend-tests gọi AI Engine thật (service ai-engine) cho 9 case kiểm chứng.
build=$services
[ "$target" != ai ] && build="$build ai-engine"

# shellcheck disable=SC2086
compose build $build || exit 1

status=0
for service in $services; do
  echo "==> $service (project $project)"
  compose run --rm "$service" "$@" || status=1
done
exit "$status"
