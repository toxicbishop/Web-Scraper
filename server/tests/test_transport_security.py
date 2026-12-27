import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scraper.browser_proxy import public_proxy
from scraper.security import public_addresses, validate_public_http_url
from scraper.transport import PublicAdapter, public_get


class TransportSecurityTests(unittest.TestCase):
    def test_mixed_dns_answers_and_ipv6_tunnels_are_rejected(self):
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80)),
                   (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]
        with patch("scraper.security.socket.getaddrinfo", return_value=answers):
            with self.assertRaises(ValueError):
                public_addresses("example.org", 80)
        for url in ["http://[::ffff:127.0.0.1]/", "http://[2002:7f00:1::]/", "http://[64:ff9b::7f00:1]/",
                    "http://example.org:0/", "http://example.org\\@localhost/",
                    "http://@example.org/", "http://example.org/\nother"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_public_http_url(url, resolve_dns=False)

    def test_adapter_pins_address_and_preserves_tls_identity(self):
        adapter = PublicAdapter()
        request = Mock(url="https://example.org:8443/page")
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 8443))]
        with patch("scraper.transport.public_addresses", return_value=answers) as resolve, \
                patch.object(adapter.poolmanager, "connection_from_host") as pool:
            adapter.get_connection_with_tls_context(request, True)
        resolve.assert_called_once_with("example.org", 8443)
        pool.assert_called_once_with("93.184.216.34", 8443, "https",
                                     pool_kwargs={"assert_hostname": "example.org", "server_hostname": "example.org"})

    def test_requests_disable_environment_proxies_and_redirects(self):
        with patch("scraper.transport.requests.Session") as factory:
            session = factory.return_value
            response = public_get("https://example.org", stream=True)
            self.assertFalse(session.trust_env)
            self.assertFalse(session.request.call_args.kwargs["allow_redirects"])
            response.close()
            session.close.assert_called_once()

    def test_browser_proxy_rejects_private_and_forwards_pinned_http(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"fixture")

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with public_proxy() as proxy:
                port = int(proxy.rsplit(":", 1)[1])
                with socket.create_connection(("127.0.0.1", port)) as client:
                    client.sendall(b"CONNECT 127.0.0.1:80 HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                    self.assertIn(b"403 Forbidden", client.recv(1024))
                address = (socket.AF_INET, socket.SOCK_STREAM, 6, "", server.server_address)
                with patch("scraper.browser_proxy.public_addresses", return_value=[address]) as resolve:
                    with socket.create_connection(("127.0.0.1", port)) as client:
                        client.sendall(b"GET http://example.org/page HTTP/1.1\r\nHost: example.org\r\n\r\n")
                        data = bytearray()
                        while chunk := client.recv(4096):
                            data.extend(chunk)
                    self.assertIn(b"fixture", data)
                    resolve.assert_called_once_with("example.org", 80)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
