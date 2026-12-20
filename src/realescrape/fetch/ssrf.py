from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import urlparse

ResolverFn = Callable[[str], list[str]]

_BLOCKED_HOSTNAMES = {"localhost", "metadata.google.internal"}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal")


class SSRFBlockedError(ValueError):
    """Raised when a URL targets a disallowed scheme, host, or private/metadata IP."""


def _default_resolver(hostname: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"DNS resolution failed for host {hostname!r}") from exc
    return sorted({str(info[4][0]) for info in infos})


def _is_disallowed_ip(raw_ip: str) -> bool:
    ip = ipaddress.ip_address(raw_ip)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_egress_url(
    url: str,
    *,
    block_private_ips: bool = True,
    resolver: ResolverFn | None = None,
) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise SSRFBlockedError(f"Disallowed URL scheme: {parsed.scheme!r}")
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise SSRFBlockedError("URL must include a hostname")

    if not block_private_ips:
        return

    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_BLOCKED_SUFFIXES):
        raise SSRFBlockedError(f"Blocked internal hostname: {hostname!r}")

    try:
        ipaddress.ip_address(hostname)
        ips = [hostname]
    except ValueError:
        resolve = resolver or _default_resolver
        ips = resolve(hostname)

    if not ips:
        raise SSRFBlockedError(f"No IP addresses resolved for {hostname!r}")

    for raw_ip in ips:
        if _is_disallowed_ip(raw_ip):
            raise SSRFBlockedError(f"Blocked disallowed IP {raw_ip} for host {hostname!r}")
