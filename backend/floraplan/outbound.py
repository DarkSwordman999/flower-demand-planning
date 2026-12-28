"""Supplier HTTPS destination policy; DNS checks are not an egress firewall."""
import ipaddress
import re
import socket
from urllib.parse import urlsplit

from .config import get_settings


class DestinationError(ValueError):
    pass


def _origin(url: str) -> tuple[str, int]:
    if not url or re.search(r"[\x00-\x20\x7f\\]", url):
        raise DestinationError("Invalid supplier HTTPS destination")
    try:
        p = urlsplit(url)
        host = p.hostname or ""
        port = 443 if p.port is None else p.port
        if (p.scheme != "https" or not host or p.username is not None
                or p.password is not None or p.fragment or port != 443
                or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host)
                or "." not in host or ".." in host):
            raise DestinationError("Invalid supplier HTTPS destination")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise DestinationError("Direct IP addresses are prohibited")
        if p.netloc.lower() not in {host, f"{host}:443"}:
            raise DestinationError("Invalid supplier HTTPS origin")
        return host, port
    except (ValueError, UnicodeError) as exc:
        raise DestinationError("Invalid supplier HTTPS destination") from exc


def validate_supplier_url(url: str, *, resolve: bool = False) -> None:
    origin = _origin(url)
    allowed = set()
    for entry in get_settings().supplier_api_allowed_origins.split(","):
        entry = entry.strip()
        if entry:
            approved = _origin(entry)
            parsed = urlsplit(entry)
            if parsed.path not in ("", "/") or parsed.query:
                raise DestinationError("Invalid supplier HTTPS allowlist")
            allowed.add(approved)
    if origin not in allowed:
        raise DestinationError("Supplier HTTPS origin is not approved")
    if resolve:
        try:
            addresses = socket.getaddrinfo(*origin, type=socket.SOCK_STREAM)
            ips = [ipaddress.ip_address(item[4][0]) for item in addresses]
        except (OSError, ValueError) as exc:
            raise DestinationError("Supplier DNS resolution failed") from exc
        if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved
                          or getattr(ip, "ipv4_mapped", None) is not None for ip in ips):
            raise DestinationError("Supplier DNS returned a prohibited address")
