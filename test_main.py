import json
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer
from unittest import mock

import main

ROWS = [
    {"email": "a@gmail.com", "promo_code": "X", "registered_at": "2026-01-02"},
    {"email": "b@gmail.com", "promo_code": None, "registered_at": "2026-01-01"},
    {"email": "c@corp.fr", "promo_code": "X", "registered_at": None},
]


def test_stats():
    s = main.compute_stats(ROWS)
    assert (s["total"], s["done"], s["pending"]) == (3, 2, 1)
    assert [p["t"] for p in s["series"]] == ["2026-01-01", "2026-01-02"]
    assert s["by_domain"] == {"gmail.com": 2}
    assert s["by_promo"] == {"X": 1, "(aucun)": 1}


def test_empty():
    assert main.compute_stats([])["total"] == 0


def _serve():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), main.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def test_http_and_auth():
    srv, base = _serve()
    with mock.patch.object(main, "d1_query", return_value=[{"results": ROWS}]):
        assert json.load(urllib.request.urlopen(base + "/data"))["done"] == 2
        assert b"<canvas" in urllib.request.urlopen(base + "/").read()
        with mock.patch.object(main, "PASSWORD", "pw"):
            try:
                urllib.request.urlopen(base + "/data")
                assert False
            except urllib.error.HTTPError as e:
                assert e.code == 401
            assert urllib.request.urlopen(base + "/health").status == 200
            req = urllib.request.Request(base + "/data", headers={"Authorization": "Basic " + __import__("base64").b64encode(b"admin:pw").decode()})
            assert urllib.request.urlopen(req).status == 200
    srv.shutdown()


def test_d1_error():
    srv, base = _serve()
    with mock.patch.object(main, "d1_query", side_effect=RuntimeError("boom")):
        assert "boom" in json.load(urllib.request.urlopen(base + "/data"))["error"]
    srv.shutdown()


def test_chart_js_served_locally():
    srv, base = _serve()
    assert b"Chart.js" in urllib.request.urlopen(base + "/chart.js").read(300)
    assert b'src="/chart.js"' in urllib.request.urlopen(base + "/").read()
    srv.shutdown()
