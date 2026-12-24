#!/bin/sh
# Container entrypoint: apply migrations, then start the web server.
# Any arguments replace the server command, e.g. `docker run ... scm python -m app.cli backup list`.
set -eu

if [ "$#" -gt 0 ]; then
    exec "$@"
fi

python -m app.cli db upgrade

# --proxy-headers: the visitor's address and "https" come from X-Forwarded-* of the reverse
# proxy (Caddy in compose; Synology, Tailscale or another one on the host). Unset,
# peers on the container's own Docker networks are believed: the proxy container and the
# host. Set FORWARDED_ALLOW_IPS when your proxy has another address, and to 127.0.0.1 when
# the port is open to the network without a proxy (docs/deployment.md).
proxies="${FORWARDED_ALLOW_IPS:-$(python -I /usr/local/bin/scm-trusted-proxies || true)}"
exec uvicorn app.main:create_app --factory \
    --host 0.0.0.0 --port 8000 \
    --proxy-headers --forwarded-allow-ips="${proxies:-127.0.0.1}"
