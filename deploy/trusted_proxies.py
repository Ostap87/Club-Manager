"""Prints whose X-Forwarded-* headers the container believes, for uvicorn's
``--forwarded-allow-ips``: the loopback and the Docker networks the container is on.

In a Docker network the direct peers are the other containers of the project (Caddy) and
the gateway, which is the host (a proxy of a NAS, Tailscale). This default is meant for an
app behind such a proxy, with the port bound to 127.0.0.1. Docker may also pass on visitors
of a port that is open to the network as the gateway (Docker Desktop, IPv6, the userland
proxy), so an app that is open without a proxy needs ``FORWARDED_ALLOW_IPS=127.0.0.1``
(docs/deployment.md). Standard library only; never fails: at worst the loopback.
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path

LOOPBACK = ("127.0.0.1", "::1")
ROUTES = Path("/proc/net/route")
# Interfaces that Docker gives a container. With the host's network the names are other
# ones (enp3s0, docker0), and its networks are full of computers that are no proxies.
CONTAINER_INTERFACE = re.compile(r"eth\d+")
UP, GATEWAY = 0x1, 0x2


def networks(table: str) -> list[str]:
    """The directly connected networks in the text of ``/proc/net/route``."""
    found: list[str] = []
    for line in table.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 8 or not CONTAINER_INTERFACE.fullmatch(fields[0]):
            continue
        try:
            flags = int(fields[3], 16)
            # The kernel prints the bytes in the order of the processor: little-endian on
            # both architectures of the image.
            address, mask = (
                ipaddress.IPv4Address(int(fields[i], 16).to_bytes(4, "little")) for i in (1, 7)
            )
            network = ipaddress.ip_network(f"{address}/{mask}")
        except ValueError:
            continue
        if flags & UP and not flags & GATEWAY and network.prefixlen >= 8:
            found.append(str(network))
    return list(dict.fromkeys(found))


def main() -> None:
    try:
        table = ROUTES.read_text("ascii", errors="replace")
    except OSError:
        table = ""
    print(",".join([*LOOPBACK, *networks(table)]))


if __name__ == "__main__":
    main()
