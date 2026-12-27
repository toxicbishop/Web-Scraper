import ipaddress
import socket
from urllib.parse import urlparse

_BLOCKED_HOSTNAMES = {"localhost", "localhost.localdomain"}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal")
_TRANSLATION_NETWORKS = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))


def _is_public_ip(ip_str: str) -> bool:
    """Return True only if ip_str is a globally routable IP address."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped or addr.sixtofour or addr.teredo or any(addr in net for net in _TRANSLATION_NETWORKS):
            return False
    return addr.is_global and not addr.is_multicast


def public_addresses(hostname, port):
    """Resolve once and return only verified socket addresses for connection."""
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("Could not resolve target host") from exc
    if not infos or any(not _is_public_ip(info[4][0].split("%", 1)[0]) for info in infos):
        raise ValueError("Target resolves to a non-public IP address")
    return infos


def validate_public_http_url(raw_url: str, *, resolve_dns: bool = True) -> str:
    """
    Validate that raw_url is an http(s) URL targeting a public host.
    Raises ValueError for invalid schemes, credentials, or private/loopback/link-local targets.
    """
    url = (raw_url or "").strip()
    if not url:
        raise ValueError("URL is required")
    if any(ord(char) < 32 or ord(char) == 127 for char in url) or "\\" in url:
        raise ValueError("URL contains invalid characters")

    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError("Only http and https URLs are allowed")

    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URLs with embedded credentials are not allowed")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValueError("URL must include a valid hostname")
    try:
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme.lower() == "https" else 80)
    except ValueError as exc:
        raise ValueError("Invalid target port") from exc
    if "%" in hostname or not 1 <= port <= 65535:
        raise ValueError("Invalid target hostname or port")

    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_BLOCKED_SUFFIXES):
        raise ValueError("Target host is not allowed")

    # Check IP literals directly (handles decimal/hex/IPv6 normalized by ipaddress when bracketed).
    try:
        addr = ipaddress.ip_address(hostname)
    except ValueError:
        addr = None

    if addr is not None:
        if not _is_public_ip(str(addr)):
            raise ValueError("Target IP address is not publicly routable")
        return url

    if resolve_dns:
        public_addresses(hostname, port)

    return url
