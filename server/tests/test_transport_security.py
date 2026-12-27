import socket
import ssl
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scraper.browser_proxy import public_proxy
from scraper.security import public_addresses, validate_public_http_url
from scraper.transport import public_get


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
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 8443))]
        with patch("scraper.transport.public_addresses", return_value=answers) as resolve, \
                patch("scraper.transport.urllib3.HTTPSConnectionPool") as pool, \
                patch("scraper.transport.requests.adapters.HTTPAdapter.build_response", return_value=Mock()):
            response = public_get("https://example.org:8443/page")
            response.close()
        resolve.assert_called_once_with("example.org", 8443)
        pool.assert_called_once_with("93.184.216.34", 8443, server_hostname="example.org",
            assert_hostname="example.org", cert_reqs="CERT_REQUIRED", ca_certs=__import__("requests").certs.where())
        args = pool.return_value.urlopen.call_args
        self.assertEqual(args.args, ("GET", "/page"))
        self.assertFalse(args.kwargs["redirect"])
        self.assertFalse(args.kwargs["retries"])

    def test_http_connects_to_pinned_address_without_following_redirects(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1/private")
                self.end_headers()
                self.wfile.write(self.headers["Host"].encode())

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        address = (socket.AF_INET, socket.SOCK_STREAM, 6, "", server.server_address)
        try:
            with patch("scraper.transport.public_addresses", return_value=[address]) as resolve:
                response = public_get(f"http://example.org:{server.server_port}/page")
                try:
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(response.content, f"example.org:{server.server_port}".encode())
                finally:
                    response.close()
                resolve.assert_called_once_with("example.org", server.server_port)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_https_verifies_original_hostname_on_pinned_socket(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        import requests

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "example.org")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
                .not_valid_after(now + timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("example.org")]), critical=False)
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                .sign(key, hashes.SHA256()))
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"secure")

            def log_message(self, *args):
                pass

        with tempfile.TemporaryDirectory() as directory:
            cert_path, key_path = Path(directory) / "cert.pem", Path(directory) / "key.pem"
            cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(cert_path, key_path)
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            address = (socket.AF_INET, socket.SOCK_STREAM, 6, "", server.server_address)
            try:
                with patch("scraper.transport.public_addresses", return_value=[address]), \
                        patch("scraper.transport.requests.certs.where", return_value=str(cert_path)):
                    response = public_get(f"https://example.org:{server.server_port}/")
                    try:
                        self.assertEqual(response.content, b"secure")
                    finally:
                        response.close()
                    with self.assertRaises(requests.exceptions.ConnectionError):
                        public_get(f"https://wrong.example.org:{server.server_port}/")
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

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
