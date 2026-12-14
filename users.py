"""Gestion des utilisateurs à inscrire : schéma, liste, ajout, import Excel."""

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

from d1 import d1_query

TABLE = "users"
MAX_ATTEMPTS = 3
DEFAULT_PROMO = "RAC"
PAGE_SIZE = 50
MAX_IMPORT_ROWS = 2000
CHUNK_ROWS = 16  # D1 accepte au maximum 100 paramètres liés par requête

FIELDS = ["nom", "prenom", "password", "email", "promo_code", "username"]
REQUIRED = ["nom", "prenom", "password", "email", "username"]
LABELS = {
    "nom": "Nom",
    "prenom": "Prénom",
    "password": "Mot de passe",
    "email": "Email",
    "username": "Username",
}
HEADERS = {
    "nom": "nom",
    "prenom": "prenom",
    "prénom": "prenom",
    "mot de passe": "password",
    "password": "password",
    "email": "email",
    "e-mail": "email",
    "code promo": "promo_code",
    "promo": "promo_code",
    "username": "username",
}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

CREATE_TABLE_SQL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    nom             TEXT NOT NULL,
    prenom          TEXT NOT NULL,
    password        TEXT NOT NULL,
    email           TEXT NOT NULL UNIQUE,
    promo_code      TEXT,
    username        TEXT NOT NULL UNIQUE,
    created_at      TEXT DEFAULT (datetime('now')),
    registered_at   TEXT,
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT,
    last_attempt_at TEXT
);
"""
EXTRA_COLUMNS = {
    "registered_at": "TEXT",
    "attempts": "INTEGER NOT NULL DEFAULT 0",
    "last_error": "TEXT",
    "last_attempt_at": "TEXT",
}

SETTINGS_SQL = "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"

_ready = False
_lock = threading.Lock()


def ensure_schema():
    """Crée la table et ajoute les colonnes de suivi manquantes (une fois par processus)."""
    global _ready
    if _ready:
        return
    with _lock:
        if _ready:
            return
        d1_query(CREATE_TABLE_SQL)
        d1_query(SETTINGS_SQL)
        names = {c["name"] for c in d1_query(f"PRAGMA table_info({TABLE})")[0]["results"]}
        for column, ddl in EXTRA_COLUMNS.items():
            if column not in names:
                d1_query(f"ALTER TABLE {TABLE} ADD COLUMN {column} {ddl}")
        _ready = True


def clean(value):
    return None if value is None or str(value).strip() == "" else str(value).strip()


def with_default_promo(record):
    record["promo_code"] = record.get("promo_code") or DEFAULT_PROMO
    return record


def record_from_json(data):
    if not isinstance(data, dict):
        raise ValueError("Données invalides")
    return with_default_promo({f: clean(data.get(f)) for f in FIELDS})


def parse_excel(data):
    """Lit un fichier .xlsx et renvoie une liste de (numéro de ligne, enregistrement)."""
    from openpyxl import load_workbook

    try:
        wb = load_workbook(BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ValueError("Fichier illisible : un fichier .xlsx est attendu")
    try:
        rows = wb.active.iter_rows(values_only=True)
        header = next(rows, None)
        if header is None:
            raise ValueError("Le fichier est vide")
        index = {}
        for i, h in enumerate(header):
            key = HEADERS.get(str(h).strip().lower()) if h is not None else None
            if key and key not in index:
                index[key] = i
        missing = [LABELS[f] for f in REQUIRED if f not in index]
        if missing:
            raise ValueError("Colonnes manquantes : " + ", ".join(missing))

        records = []
        for line, row in enumerate(rows, start=2):
            if row is None or all(clean(v) is None for v in row):
                continue
            records.append((line, with_default_promo(
                {f: clean(row[i]) if i < len(row) else None for f, i in index.items()}
            )))
    finally:
        wb.close()
    if len(records) > MAX_IMPORT_ROWS:
        raise ValueError(f"Trop de lignes ({len(records)}), maximum {MAX_IMPORT_ROWS}")
    return records


def validate(records, emails, usernames):
    """Sépare les enregistrements valides des rejetés, avec la raison du rejet."""
    emails, usernames = set(emails), set(usernames)
    valid, rejected = [], []
    for line, r in records:
        missing = [LABELS[f] for f in REQUIRED if not r.get(f)]
        reason = None
        if missing:
            reason = "Champ manquant : " + ", ".join(missing)
        elif not EMAIL_RE.match(r["email"]):
            reason = "Email invalide"
        elif r["email"].lower() in emails:
            reason = "Email déjà présent"
        elif r["username"].lower() in usernames:
            reason = "Username déjà présent"
        if reason:
            rejected.append({"line": line, "email": r.get("email") or "", "reason": reason})
        else:
            emails.add(r["email"].lower())
            usernames.add(r["username"].lower())
            valid.append((line, r))
    return valid, rejected


def _insert_chunk(chunk):
    placeholder = "(" + ", ".join("?" * len(FIELDS)) + ")"
    sql = (
        f"INSERT OR IGNORE INTO {TABLE} ({', '.join(FIELDS)}) VALUES "
        + ", ".join([placeholder] * len(chunk))
    )
    params = [r.get(f) for _, r in chunk for f in FIELDS]
    return d1_query(sql, params)[0].get("meta", {}).get("changes", 0)


def add_users(records):
    """Ajoute des utilisateurs à inscrire. Renvoie {"added": n, "rejected": [...]}."""
    ensure_schema()
    existing = d1_query(f"SELECT lower(email) AS e, lower(username) AS u FROM {TABLE}")[0]["results"]
    valid, rejected = validate(
        records, [x["e"] for x in existing], [x["u"] for x in existing]
    )

    chunks = [valid[i:i + CHUNK_ROWS] for i in range(0, len(valid), CHUNK_ROWS)]

    def run(chunk):
        try:
            return chunk, _insert_chunk(chunk), None
        except Exception as e:
            return chunk, 0, str(e)

    added = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        for chunk, changes, error in pool.map(run, chunks):
            added += changes
            if error:
                rejected += [
                    {"line": line, "email": r["email"], "reason": f"Erreur base : {error}"}
                    for line, r in chunk
                ]
            elif changes < len(chunk):
                rejected.append(
                    {"line": chunk[0][0], "email": "",
                     "reason": f"{len(chunk) - changes} ligne(s) ignorée(s) : doublon détecté par la base"}
                )
    rejected.sort(key=lambda x: x["line"])
    return {"added": added, "rejected": rejected}


def _status_sql(status):
    if status == "registered":
        return "registered_at IS NOT NULL", []
    if status == "pending":
        return "registered_at IS NULL AND attempts < ?", [MAX_ATTEMPTS]
    if status == "failed":
        return "registered_at IS NULL AND attempts >= ?", [MAX_ATTEMPTS]
    return None, []


def list_users(status="all", query="", page=1):
    ensure_schema()
    conditions, params = [], []
    condition, extra = _status_sql(status)
    if condition:
        conditions.append(condition)
        params += extra
    query = (query or "").strip()
    if query:
        like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        conditions.append(
            "(nom LIKE ? ESCAPE '\\' OR prenom LIKE ? ESCAPE '\\' "
            "OR email LIKE ? ESCAPE '\\' OR username LIKE ? ESCAPE '\\')"
        )
        params += [like] * 4
    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    page = max(1, int(page))

    rows = d1_query(
        f"SELECT id, nom, prenom, email, password, username, promo_code, registered_at, "
        f"attempts, last_error, last_attempt_at FROM {TABLE} {where} "
        f"ORDER BY id DESC LIMIT ? OFFSET ?",
        params + [PAGE_SIZE, (page - 1) * PAGE_SIZE],
    )[0]["results"]
    matching = d1_query(f"SELECT COUNT(*) AS n FROM {TABLE} {where}", params)[0]["results"][0]["n"]
    c = d1_query(
        f"SELECT COUNT(*) AS total, "
        f"SUM(registered_at IS NOT NULL) AS registered, "
        f"SUM(registered_at IS NULL AND attempts < ?) AS pending, "
        f"SUM(registered_at IS NULL AND attempts >= ?) AS failed FROM {TABLE}",
        [MAX_ATTEMPTS, MAX_ATTEMPTS],
    )[0]["results"][0]

    for r in rows:
        if r["registered_at"]:
            r["state"] = "registered"
        elif (r["attempts"] or 0) >= MAX_ATTEMPTS:
            r["state"] = "failed"
        else:
            r["state"] = "pending"
    return {
        "users": rows,
        "page": page,
        "pages": max(1, -(-matching // PAGE_SIZE)),
        "matching": matching,
        "counts": {k: c[k] or 0 for k in ("total", "registered", "pending", "failed")},
    }


def retry_user(user_id):
    ensure_schema()
    result = d1_query(
        f"UPDATE {TABLE} SET attempts = 0 WHERE id = ? AND registered_at IS NULL", [int(user_id)]
    )
    return {"updated": result[0].get("meta", {}).get("changes", 0)}


def delete_user(user_id):
    ensure_schema()
    result = d1_query(f"DELETE FROM {TABLE} WHERE id = ?", [int(user_id)])
    return {"deleted": result[0].get("meta", {}).get("changes", 0)}


def signups_enabled():
    ensure_schema()
    rows = d1_query("SELECT value FROM settings WHERE key = 'signups_enabled'")[0]["results"]
    return bool(rows) and rows[0]["value"] == "1"


def set_signups_enabled(enabled):
    ensure_schema()
    d1_query(
        "INSERT INTO settings (key, value) VALUES ('signups_enabled', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        ["1" if enabled else "0"],
    )
    return {"enabled": bool(enabled)}
