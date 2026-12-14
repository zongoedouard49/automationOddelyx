import os
import sys
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main


class handler(main.Handler):
    def do_GET(self):
        if not main.PASSWORD:
            self._send(503, b"DASHBOARD_PASSWORD manquant", "text/plain")
            return
        target = parse_qs(urlsplit(self.path).query).get("p")
        if target:
            self.path = "/" + target[0]
        super().do_GET()
