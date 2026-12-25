#!/bin/bash
# A throw-away PostgreSQL server for the tests (tests/support/postgres.py), in Docker.
#   bash scripts/postgres_for_tests.sh start [NAME]   starts it, prints its address
#   bash scripts/postgres_for_tests.sh stop [NAME]    removes it with all its data
# The address is the container's own: it works on Linux and from other containers of the
# same Docker, not from Windows or macOS itself. Nothing is published to the network.
# Text is ordered by the Ukrainian rules (ICU), as a server set up for a club may do, so a
# list that relies on the order of SQLite is found out. fsync is off: the data is not kept.
set -eu
export MSYS_NO_PATHCONV=1
name="${2:-scm-test-postgres}"
case "${1:-}" in
  start)
    docker run --detach --rm --name "$name" --memory=512m --shm-size=128m \
      -e POSTGRES_USER=scm -e POSTGRES_PASSWORD=scm-tests-only \
      -e POSTGRES_INITDB_ARGS="--locale-provider=icu --icu-locale=uk" \
      postgres:17-alpine -c fsync=off -c full_page_writes=off -c synchronous_commit=off \
      -c shared_buffers=64MB -c max_connections=200 -c autovacuum=off >/dev/null
    # The image starts a server without TCP first, to set itself up: ask over TCP.
    for _ in $(seq 60); do
      if docker exec "$name" pg_isready -q -h 127.0.0.1 -U scm; then
        ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$name")
        echo "postgresql+psycopg://scm:scm-tests-only@$ip:5432/scm"
        exit 0
      fi
      sleep 1
    done
    docker logs "$name" >&2
    exit 1
    ;;
  stop) docker rm --force --volumes "$name" >/dev/null ;;
  *) sed -n '2,9p' "$0" >&2; exit 2 ;;
esac
