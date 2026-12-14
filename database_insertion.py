"""
Importe les utilisateurs d'un fichier Excel dans une base Cloudflare D1
via l'API REST de Cloudflare.

Prérequis :
    pip install openpyxl requests python-dotenv

Variables d'environnement (lues aussi depuis le fichier .env) :
    CF_ACCOUNT_ID   -> ID du compte Cloudflare (tableau de bord, colonne de droite)
    CF_DATABASE_ID  -> ID de la base D1 (Workers & Pages > D1 > ta base)
    CF_API_TOKEN    -> jeton API avec la permission "D1 : Edit"

Utilisation :
    python database_insertion.py utilisateurs_test.xlsx
"""

import os
import sys
import time

import requests
from dotenv import load_dotenv
from openpyxl import load_workbook

# --- Configuration -----------------------------------------------------------
load_dotenv()
ACCOUNT_ID = os.environ.get("CF_ACCOUNT_ID")
DATABASE_ID = os.environ.get("CF_DATABASE_ID")
API_TOKEN = os.environ.get("CF_API_TOKEN")

TABLE = "users"
# Correspondance colonne Excel -> colonne SQL
COLUMNS = {
    "NOM": "nom",
    "Prenom": "prenom",
    "Mot de passe": "password",
    "Email": "email",
    "Code Promo": "promo_code",
    "Username": "username",
}
# D1 accepte au maximum 100 paramètres liés par requête :
# 6 colonnes x 16 lignes = 96 paramètres.
ROWS_PER_QUERY = 100 // len(COLUMNS)

CREATE_TABLE_SQL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    nom         TEXT NOT NULL,
    prenom      TEXT NOT NULL,
    password    TEXT NOT NULL,
    email       TEXT NOT NULL UNIQUE,
    promo_code  TEXT,
    username    TEXT NOT NULL UNIQUE,
    created_at  TEXT DEFAULT (datetime('now')),
    registered_at TEXT
);
"""


# --- API D1 ------------------------------------------------------------------
def d1_query(sql, params=None, retries=3):
    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}"
        f"/d1/database/{DATABASE_ID}/query"
    )
    headers = {
        "Authorization": f"Bearer {API_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {"sql": sql}
    if params:
        payload["params"] = params

    for attempt in range(1, retries + 1):
        try:
            r = requests.post(url, headers=headers, json=payload, timeout=30)
            data = r.json()
            if r.ok and data.get("success"):
                return data["result"]
            err = data.get("errors") or r.text
            if r.status_code in (429, 500, 502, 503) and attempt < retries:
                time.sleep(2 * attempt)
                continue
            raise RuntimeError(f"Erreur D1 ({r.status_code}) : {err}")
        except requests.RequestException as e:
            if attempt == retries:
                raise
            print(f"  Erreur réseau ({e}), nouvel essai...")
            time.sleep(2 * attempt)


# --- Lecture du fichier Excel ------------------------------------------------
def read_excel(path):
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    rows = ws.iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else "" for h in next(rows)]

    missing = [c for c in COLUMNS if c not in header]
    if missing:
        sys.exit(f"Colonnes manquantes dans le fichier : {missing}")

    idx = [header.index(c) for c in COLUMNS]
    users = []
    for row in rows:
        if row is None or all(v is None for v in row):
            continue
        values = []
        for i in idx:
            v = row[i]
            values.append(None if v is None or str(v).strip() == "" else str(v).strip())
        users.append(values)
    wb.close()
    return users


# --- Programme principal -----------------------------------------------------
def main():
    if not all([ACCOUNT_ID, DATABASE_ID, API_TOKEN]):
        sys.exit("Définis CF_ACCOUNT_ID, CF_DATABASE_ID et CF_API_TOKEN avant de lancer le script.")

    path = sys.argv[1] if len(sys.argv) > 1 else "utilisateurs_test.xlsx"
    users = read_excel(path)
    print(f"{len(users)} utilisateurs lus depuis {path}")

    d1_query(CREATE_TABLE_SQL)
    existing = [c["name"] for c in d1_query(f"PRAGMA table_info({TABLE})")[0]["results"]]
    if "registered_at" not in existing:
        d1_query(f"ALTER TABLE {TABLE} ADD COLUMN registered_at TEXT")
    print(f"Table '{TABLE}' prête")

    cols_sql = ", ".join(COLUMNS.values())
    row_placeholder = "(" + ", ".join("?" * len(COLUMNS)) + ")"

    inserted = 0
    for start in range(0, len(users), ROWS_PER_QUERY):
        chunk = users[start:start + ROWS_PER_QUERY]
        sql = (
            f"INSERT OR IGNORE INTO {TABLE} ({cols_sql}) VALUES "
            + ", ".join([row_placeholder] * len(chunk))
        )
        params = [v for row in chunk for v in row]
        result = d1_query(sql, params)
        changes = result[0].get("meta", {}).get("changes", 0)
        inserted += changes
        print(f"  Lignes {start + 1}-{start + len(chunk)} : {changes} insérée(s)")

    count = d1_query(f"SELECT COUNT(*) AS n FROM {TABLE}")[0]["results"][0]["n"]
    print(f"\nTerminé : {inserted} nouvelle(s) ligne(s), {count} au total dans '{TABLE}'.")


if __name__ == "__main__":
    main()