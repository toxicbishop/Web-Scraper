"""Local forward proxy for Chromium. Every upstream socket uses a verified IP."""
import contextlib
import select
import socket
import socketserver
import threading
from urllib.parse import urlsplit, urlunsplit

from scraper.security import public_addresses, validate_public_http_url


def connect_public(host, port):
    addresses = public_addresses(host, port)
    for family, kind, protocol, _, address in addresses:
        upstream = socket.socket(family, kind, protocol)
        try:
            upstream.settimeout(15)
            upstream.connect(address)
            return upstream
        except OSError:
            upstream.close()
    raise OSError("Could not connect to public target")


class ProxyHandler(socketserver.StreamRequestHandler):
    rbufsize = 0

    def handle(self):
        upstream = None
        try:
            self.connection.settimeout(20)
            line = self.rfile.readline(8193)
            if len(line) > 8192:
                return
            method, target, version = line.decode("ascii").strip().split(" ", 2)
            headers = []
            size = 0
            while True:
                line = self.rfile.readline(8193)
                size += len(line)
                if size > 65536 or not line:
                    return
                if line == b"\r\n":
                    break
                headers.append(line)
            if method == "CONNECT":
                parts = urlsplit("//" + target)
                if not parts.hostname or parts.username is not None or not parts.port:
                    return
                validate_public_http_url("https://" + target, resolve_dns=False)
                upstream = connect_public(parts.hostname, parts.port)
                self.connection.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                validate_public_http_url(target, resolve_dns=False)
                parts = urlsplit(target)
                if parts.scheme != "http":
                    return
                upstream = connect_public(parts.hostname, parts.port or 80)
                path = urlunsplit(("", "", parts.path or "/", parts.query, ""))
                filtered = [h for h in headers if h.split(b":", 1)[0].lower()
                            not in (b"connection", b"proxy-connection", b"proxy-authorization")]
                upstream.sendall(f"{method} {path} {version}\r\n".encode("ascii")
                                 + b"".join(filtered) + b"Connection: close\r\n\r\n")
            # The buffered reader can have read ahead into a request body.
            self.connection.settimeout(None)
            upstream.settimeout(None)
            while True:
                ready, _, _ = select.select([self.connection, upstream], [], [], 60)
                if not ready:
                    break
                for source in ready:
                    data = source.recv(65536)
                    if not data:
                        return
                    (upstream if source is self.connection else self.connection).sendall(data)
        except (ValueError, OSError, UnicodeError):
            try:
                self.connection.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
            except OSError:
                return
        finally:
            if upstream:
                upstream.close()


class ProxyServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


@contextlib.contextmanager
def public_proxy():
    with ProxyServer(("127.0.0.1", 0), ProxyHandler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            thread.join()
