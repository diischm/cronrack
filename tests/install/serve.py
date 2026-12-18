"""A tiny static file server for the install tests, bound to a loopback address only.

    serve.py DIRECTORY [ADDRESS:]PORT [CERT KEY]

ADDRESS defaults to 127.0.0.1 and must be a 127.x address. With CERT and KEY it serves
https. Runs inside the throwaway test container.

Like the real server, /agent/release answers only an agent token: the one in
/srv/expected-token (the tests' fake token unless a test changes it); anything else is a
401. The Date header is shifted by the seconds in /srv/date-offset, if that file exists,
so a test can fake a server whose clock is off. Every request is logged to
/var/log/fake-requests.log as "PATH auth=yes|no" (whether an Authorization header came
along), so a test can check what a command sent.
"""

import functools
import http.server
import ssl
import sys
import time
from pathlib import Path

EXPECTED_TOKEN = Path("/srv/expected-token")
DATE_OFFSET = Path("/srv/date-offset")
REQUEST_LOG = Path("/var/log/fake-requests.log")


class Handler(http.server.SimpleHTTPRequestHandler):
    def date_time_string(self, timestamp=None):
        offset = 0
        try:
            offset = int(DATE_OFFSET.read_text().strip() or "0")
        except (OSError, ValueError):
            pass
        return super().date_time_string((time.time() if timestamp is None else timestamp) + offset)

    def do_GET(self):
        auth = "yes" if self.headers.get("Authorization") else "no"
        with REQUEST_LOG.open("a") as log:
            log.write(f"{self.path} auth={auth}\n")
        if self.path.split("?", 1)[0] == "/agent/release":
            token = EXPECTED_TOKEN.read_text().strip() if EXPECTED_TOKEN.exists() else ""
            if not token or self.headers.get("Authorization") != f"Bearer {token}":
                self.send_response(401)
                self.send_header("WWW-Authenticate", "Bearer")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        super().do_GET()


def main() -> None:
    directory = sys.argv[1]
    address, _, port = sys.argv[2].rpartition(":")
    address = address or "127.0.0.1"
    if not address.startswith("127."):
        sys.exit(f"serve.py binds to loopback addresses only, not {address}")
    handler = functools.partial(Handler, directory=directory)
    server = http.server.ThreadingHTTPServer((address, int(port)), handler)
    if len(sys.argv) == 5:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(sys.argv[3], sys.argv[4])
        server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
