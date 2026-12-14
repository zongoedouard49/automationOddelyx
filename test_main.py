import json
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer
from unittest import mock

import main
import pytest

@pytest.fixture(autouse=True)
def no_password():
    with mock.patch.object(main, "PASSWORD", None), \
         mock.patch.dict("os.environ", {"VERCEL": ""}), \
         mock.patch.object(main.users, "ensure_schema"), \
         mock.patch.object(main.users, "signups_enabled", return_value=True):
        yield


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


def test_cron_route():
    import lancer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), main.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/cron"

    def call(headers=None):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=headers or {})).status
        except urllib.error.HTTPError as e:
            return e.code

    with mock.patch.dict("os.environ", {"CRON_SECRET": ""}):
        assert call() == 503
    with mock.patch.dict("os.environ", {"CRON_SECRET": "s"}):
        assert call() == 401
        assert call({"Authorization": "Bearer bad"}) == 401
        with mock.patch.object(lancer.users, "signups_enabled", return_value=False):
            assert call({"Authorization": "Bearer s"}) == 200  # inscriptions arrêtées
        with mock.patch.object(lancer.users, "signups_enabled", return_value=True), \
             mock.patch.object(lancer, "signup_blocked_reason", return_value="x"):
            assert call({"Authorization": "Bearer s"}) == 409
            assert call({"Authorization": "s"}) == 409
            assert call({"Authorization": "Bearer  s  "}) == 409
        with mock.patch.object(lancer.users, "signups_enabled", return_value=True), \
             mock.patch.object(lancer, "signup_blocked_reason", return_value=None), \
             mock.patch.object(lancer.sinup, "ensure_tracking_column"), \
             mock.patch.object(lancer.sinup, "register_next", return_value=True):
            assert call({"Authorization": "Bearer s"}) == 200
    srv.shutdown()


def test_signup_activity():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
    rows = [
        {"email": "alice@gmail.com", "promo_code": "X", "registered_at": "2026-12-14 11:55:00"},
        {"email": "bob@gmail.com", "promo_code": None, "registered_at": "2026-12-14 09:00:00"},
        {"email": "carl@gmail.com", "promo_code": None, "registered_at": None},
    ]
    s = main.compute_stats(rows, now)
    assert s["state"] == "active" and s["last_age"] == 300
    assert (s["last_hour"], s["last_day"]) == (1, 2)
    assert s["recent"][0]["email"] == "al***@gmail.com"
    s = main.compute_stats(rows, datetime(2026, 12, 14, 13, 0, 0, tzinfo=timezone.utc))
    assert s["state"] == "idle"
    assert main.compute_stats([], now)["state"] == "none"
    done_rows = [r for r in rows if r["registered_at"]]
    assert main.compute_stats(done_rows, now)["state"] == "done"
