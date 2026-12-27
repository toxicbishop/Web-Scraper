"""Use the same hostname representation for stored URLs and domain filters."""
import ipaddress
import re
from urllib.parse import urlsplit


def hostname(value):
    raw = value.strip()
    try:
        return ipaddress.ip_address(raw).compressed
    except ValueError:
        pass
    parts = urlsplit(raw if "://" in raw else "//" + raw)
    if not parts.hostname or parts.username is not None or parts.scheme not in ("", "http", "https"):
        raise ValueError("Invalid host")
    host = parts.hostname.rstrip(".")
    if ":" in host:
        return ipaddress.IPv6Address(host).compressed
    name = host.encode("idna").decode("ascii").lower()
    if len(name) > 253 or not all(re.fullmatch(r"[a-z0-9_][a-z0-9_-]{0,62}", label)
                                  for label in name.split(".")):
        raise ValueError("Invalid host")
    return name


def stored_host(url):
    try:
        return hostname(url)
    except ValueError:
        # Preserve legacy records even if an old URL cannot be parsed.
        return None
