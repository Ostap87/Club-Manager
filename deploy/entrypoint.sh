#!/bin/sh
# Container entrypoint: apply migrations, then start the web server.
# Any arguments replace the server command, e.g. `docker run ... garda python -m app.cli backup list`.
set -eu

if [ "$#" -gt 0 ]; then
    exec "$@"
fi

python -m app.cli db upgrade

# --proxy-headers: trust X-Forwarded-* from the reverse proxy (Caddy, Synology, Traefik).
# FORWARDED_ALLOW_IPS narrows which peers are trusted; "*" is fine when port 8000 is only
# reachable through the proxy (see docs/deployment.md).
exec uvicorn app.main:create_app --factory \
    --host 0.0.0.0 --port 8000 \
    --proxy-headers --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-*}"
