import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from io import BytesIO
from unittest import mock

import pytest
from openpyxl import Workbook

import main
import sinup
import users


@pytest.fixture(autouse=True)
def isolate():
    with mock.patch.object(users, "ensure_schema"), mock.patch.object(main, "PASSWORD", None), \
         mock.patch.dict("os.environ", {"VERCEL": ""}):
        yield


def xlsx(rows):
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


HEADER = ["NOM", "Prenom", "Mot de passe", "Email", "Code Promo", "Username"]


def test_parse_excel_ok_and_skips_blank_lines():
    data = xlsx([HEADER, ["Doe", "Jo", "pw", "jo@x.com", None, "jo"], [None] * 6, ["A", "B", "p", "a@x.com", "RAC", "ab"]])
    rows = users.parse_excel(data)
    assert [line for line, _ in rows] == [2, 4]
    assert rows[1][1]["promo_code"] == "RAC"


def test_parse_excel_errors():
    with pytest.raises(ValueError, match="Colonnes manquantes"):
        users.parse_excel(xlsx([["NOM", "Email"], ["a", "b"]]))
    with pytest.raises(ValueError, match="illisible"):
        users.parse_excel(b"pas un excel")
    with pytest.raises(ValueError, match="vide"):
        users.parse_excel(xlsx([]))


def test_validate_reasons():
    ok = {"nom": "A", "prenom": "B", "password": "p", "email": "a@x.com", "username": "ab", "promo_code": None}
    records = [
        (2, ok),
        (3, {**ok, "email": "a@x.com", "username": "other"}),
        (4, {**ok, "email": "b@x.com", "username": "AB"}),
        (5, {**ok, "email": "pas-un-email", "username": "c"}),
        (6, {**ok, "email": "d@x.com", "username": "d", "nom": None}),
        (7, {**ok, "email": "e@x.com", "username": "e"}),
    ]
    valid, rejected = users.validate(records, ["z@x.com"], [])
    assert [line for line, _ in valid] == [2, 7]
    reasons = {r["line"]: r["reason"] for r in rejected}
    assert reasons[3] == "Email déjà présent"
    assert reasons[4] == "Username déjà présent"
    assert reasons[5] == "Email invalide"
    assert reasons[6] == "Champ manquant : Nom"


def test_add_users_inserts_and_reports():
    calls = []

    def fake(sql, params=None):
        calls.append((sql, params))
        if sql.startswith("SELECT lower"):
            return [{"results": [{"e": "old@x.com", "u": "old"}]}]
        return [{"meta": {"changes": len(params) // len(users.FIELDS)}}]

    ok = {"nom": "A", "prenom": "B", "password": "p", "promo_code": None}
    records = [(2, {**ok, "email": "a@x.com", "username": "a"}),
               (3, {**ok, "email": "old@x.com", "username": "n"})]
    with mock.patch.object(users, "d1_query", fake):
        result = users.add_users(records)
    assert result["added"] == 1
    assert result["rejected"] == [{"line": 3, "email": "old@x.com", "reason": "Email déjà présent"}]
    insert = [c for c in calls if c[0].startswith("INSERT")][0]
    assert len(insert[1]) == len(users.FIELDS)


def test_add_users_database_error_is_reported():
    def fake(sql, params=None):
        if sql.startswith("SELECT lower"):
            return [{"results": []}]
        raise RuntimeError("D1 indisponible")

    rec = {"nom": "A", "prenom": "B", "password": "p", "promo_code": None, "email": "a@x.com", "username": "a"}
    with mock.patch.object(users, "d1_query", fake):
        result = users.add_users([(2, rec)])
    assert result["added"] == 0
    assert "D1 indisponible" in result["rejected"][0]["reason"]


def test_list_users_states_and_filters():
    seen = []

    def fake(sql, params=None):
        seen.append((sql, params))
        if "LIMIT ?" in sql:
            return [{"results": [
                {"id": 3, "registered_at": "2026-12-14 10:00:00", "attempts": 0},
                {"id": 2, "registered_at": None, "attempts": 3},
                {"id": 1, "registered_at": None, "attempts": 1},
            ]}]
        if "COUNT(*) AS n" in sql:
            return [{"results": [{"n": 120}]}]
        return [{"results": [{"total": 120, "registered": 10, "pending": None, "failed": 1}]}]

    with mock.patch.object(users, "d1_query", fake):
        d = users.list_users("failed", "50%", 2)
    assert [u["state"] for u in d["users"]] == ["registered", "failed", "pending"]
    assert d["pages"] == 3 and d["counts"]["pending"] == 0
    sql, params = seen[0]
    assert "attempts >= ?" in sql and "ESCAPE" in sql
    assert params[0] == users.MAX_ATTEMPTS and "50\\%" in params[1] and params[-1] == users.PAGE_SIZE


def test_sinup_records_failure_reason():
    resp = mock.Mock(status_code=429)
    resp.json.return_value = {"error": "too_many_attempts", "message": "Trop vite"}
    assert sinup.failure_reason(resp) == "HTTP 429 too_many_attempts : Trop vite"
    resp.json.side_effect = ValueError
    resp.text = "Bad gateway"
    assert sinup.failure_reason(resp) == "HTTP 429 Bad gateway"

    with mock.patch.object(sinup, "SIGNUP_URL", "https://test.example/api/auth/signup"), \
         mock.patch.object(users, "signups_enabled", return_value=True), \
         mock.patch.object(sinup, "next_pending_user", return_value={"id": 5, "email": "a@x.com"}), \
         mock.patch.object(sinup, "signup", return_value=mock.Mock(ok=False, status_code=500, **{"json.side_effect": ValueError, "text": "boom"})), \
         mock.patch.object(sinup, "mark_failed") as failed, \
         mock.patch.object(sinup, "mark_registered") as registered:
        assert sinup.register_next() is True
    failed.assert_called_once_with(5, "HTTP 500 boom")
    registered.assert_not_called()


def serve():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), main.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def call(url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_routes_and_csrf():
    srv, base = serve()
    xhr = {"X-Requested-With": "fetch"}
    with mock.patch.object(users, "list_users", return_value={"users": []}), \
         mock.patch.object(users, "add_users", return_value={"added": 1, "rejected": []}) as add:
        assert call(base + "/api/users?status=failed&q=a&page=2")[0] == 200
        assert "Paramètres".encode() in call(base + "/parametres")[1]

        body = json.dumps({"nom": "A", "prenom": "B", "password": "p", "email": "a@x.com", "username": "a"}).encode()
        assert call(base + "/api/users", body)[0] == 403  # sans en-tête anti-CSRF
        assert call(base + "/api/users", body, xhr)[0] == 200
        assert add.call_args[0][0][0][1]["email"] == "a@x.com"
        assert call(base + "/api/users", b"pas du json", xhr)[0] == 400
        assert call(base + "/api/users/import", b"pas un excel", xhr)[0] == 400
        assert call(base + "/api/users/import", xlsx([HEADER, ["A", "B", "p", "a@x.com", None, "a"]]), xhr)[0] == 200
        assert call(base + "/api/inconnu", b"{}", xhr)[0] == 404
    srv.shutdown()


def test_write_routes_require_auth():
    srv, base = serve()
    with mock.patch.object(main, "PASSWORD", "pw"):
        assert call(base + "/api/users", b"{}", {"X-Requested-With": "fetch"})[0] == 401
        assert call(base + "/api/users")[0] == 401
        assert call(base + "/parametres")[0] == 401
    srv.shutdown()


def test_default_promo_is_rac():
    rows = users.parse_excel(xlsx([HEADER, ["A", "B", "p", "a@x.com", None, "a"], ["C", "D", "p", "c@x.com", "XYZ", "c"]]))
    assert [r["promo_code"] for _, r in rows] == ["RAC", "XYZ"]
    no_promo_column = users.parse_excel(xlsx([["NOM", "Prenom", "Mot de passe", "Email", "Username"], ["A", "B", "p", "a@x.com", "a"]]))
    assert no_promo_column[0][1]["promo_code"] == "RAC"
    assert users.record_from_json({"nom": "A", "prenom": "B", "password": "p", "email": "a@x.com", "username": "a"})["promo_code"] == "RAC"


def test_list_users_exposes_password_column():
    seen = []

    def fake(sql, params=None):
        seen.append(sql)
        if "LIMIT ?" in sql:
            return [{"results": []}]
        if "COUNT(*) AS n" in sql:
            return [{"results": [{"n": 0}]}]
        return [{"results": [{"total": 0, "registered": 0, "pending": 0, "failed": 0}]}]

    with mock.patch.object(users, "d1_query", fake):
        users.list_users()
    assert "password" in seen[0]


def test_signups_switch_default_off_and_persist():
    store = {}

    def fake(sql, params=None):
        if sql.startswith("SELECT value"):
            return [{"results": [{"value": store["v"]}] if "v" in store else []}]
        store["v"] = params[0]
        return [{"results": []}]

    with mock.patch.object(users, "d1_query", fake):
        assert users.signups_enabled() is False
        assert users.set_signups_enabled(True) == {"enabled": True}
        assert users.signups_enabled() is True
        users.set_signups_enabled(False)
        assert users.signups_enabled() is False


def test_sinup_does_nothing_when_stopped():
    with mock.patch.object(sinup, "SIGNUP_URL", "https://test.example/api/auth/signup"), \
         mock.patch.object(users, "signups_enabled", return_value=False), \
         mock.patch.object(sinup, "next_pending_user") as nxt:
        assert sinup.register_next() is True
    nxt.assert_not_called()


def test_signups_route_requires_auth_and_header():
    srv, base = serve()
    xhr = {"X-Requested-With": "fetch"}
    with mock.patch.object(users, "set_signups_enabled", return_value={"enabled": True}) as setter:
        assert call(base + "/api/signups", b'{"enabled": true}')[0] == 403
        assert call(base + "/api/signups", b'{"enabled": true}', xhr)[0] == 200
        setter.assert_called_once_with(True)
        assert call(base + "/api/signups", b"{}", xhr)[0] == 400
        with mock.patch.object(main, "PASSWORD", "pw"):
            assert call(base + "/api/signups", b'{"enabled": true}', xhr)[0] == 401
    srv.shutdown()


def test_delete_user():
    seen = []

    def fake(sql, params=None):
        seen.append((sql, params))
        return [{"meta": {"changes": 1}, "results": []}]

    with mock.patch.object(users, "d1_query", fake):
        assert users.delete_user("7") == {"deleted": 1}
    assert seen[-1] == ("DELETE FROM users WHERE id = ?", [7])
    with mock.patch.object(users, "d1_query", fake), pytest.raises(ValueError):
        users.delete_user("abc")


def test_delete_route():
    srv, base = serve()
    xhr = {"X-Requested-With": "fetch"}
    with mock.patch.object(users, "delete_user", return_value={"deleted": 1}) as delete:
        assert call(base + "/api/users/delete", b'{"id": 3}')[0] == 403
        assert call(base + "/api/users/delete", b'{"id": 3}', xhr)[0] == 200
        delete.assert_called_once_with(3)
        assert call(base + "/api/users/delete", b"{}", xhr)[0] == 400
        with mock.patch.object(main, "PASSWORD", "pw"):
            assert call(base + "/api/users/delete", b'{"id": 3}', xhr)[0] == 401
    srv.shutdown()
