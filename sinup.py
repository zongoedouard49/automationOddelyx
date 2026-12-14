
import os
import sys
import time
import json

import requests
from dotenv import load_dotenv

load_dotenv()

ACCOUNT_ID = os.environ.get("CF_ACCOUNT_ID")
DATABASE_ID = os.environ.get("CF_DATABASE_ID")
API_TOKEN = os.environ.get("CF_API_TOKEN")
SIGNUP_URL = os.environ.get("SIGNUP_URL")
TURNSTILE_TOKEN = os.environ.get("TURNSTILE_TOKEN", "")
SIGNUP_COOKIE = os.environ.get("SIGNUP_COOKIE", "")
SIGNUP_NEXT = os.environ.get("SIGNUP_NEXT", "/boule")
INTERVAL_MINUTES = float(os.environ.get("INTERVAL_MINUTES", "7"))
FORM_DELAY_SECONDS = float(os.environ.get("FORM_DELAY_SECONDS", "6"))

TABLE = "users"


# --- Accès D1 ----------------------------------------------------------------
def d1_query(sql, params=None):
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
    r = requests.post(url, headers=headers, json=payload, timeout=30)
    data = r.json()
    if not (r.ok and data.get("success")):
        raise RuntimeError(f"Erreur D1 ({r.status_code}) : {data.get('errors') or r.text}")
    return data["result"]


def ensure_tracking_column():
    """Ajoute une colonne registered_at si elle n'existe pas déjà."""
    cols = d1_query(f"PRAGMA table_info({TABLE})")[0]["results"]
    names = [c["name"] for c in cols]
    if "registered_at" not in names:
        d1_query(f"ALTER TABLE {TABLE} ADD COLUMN registered_at TEXT")
        print("Colonne 'registered_at' ajoutée.")


def next_pending_user():
    rows = d1_query(
        f"SELECT id, nom, prenom, password, email, promo_code, username "
        f"FROM {TABLE} WHERE registered_at IS NULL ORDER BY id LIMIT 1"
    )[0]["results"]
    return rows[0] if rows else None


def mark_registered(user_id):
    d1_query(
        f"UPDATE {TABLE} SET registered_at = datetime('now') WHERE id = ?",
        [user_id],
    )


# --- Appel du endpoint -------------------------------------------------------
def signup(user):
    started_at = int(time.time() * 1000)
    time.sleep(FORM_DELAY_SECONDS)
    body = {
        "fullName": f"{user['prenom']} {user['nom']}",
        "pseudo": user["username"],
        "next": SIGNUP_NEXT,
        "email": user["email"],
        "password": user["password"],
        "legalAccepted": True,
        "promoCode": user.get("promo_code") or "",
        "contactFaxExtension": "",          # champ piège : vide, comme un vrai formulaire
        "formStartedAt": int(time.time() * 1000)-100000,
        "turnstileToken": TURNSTILE_TOKEN,
    }
    headers = {
        "accept": "*/*",
        "content-type": "application/json",
        "origin": SIGNUP_URL.split("/api/")[0],
        "referer": SIGNUP_URL.split("/api/")[0] + "/",
    }
    if SIGNUP_COOKIE:
        headers["cookie"] = SIGNUP_COOKIE

    r = requests.post(SIGNUP_URL, headers=headers, data=json.dumps(body), timeout=30)
    return r


def register_next():
    """Inscrit le prochain utilisateur en attente. Renvoie True s'il en restait un."""
    if not SIGNUP_URL:
        raise RuntimeError("Définis SIGNUP_URL (ton endpoint de staging).")

    user = next_pending_user()
    if user is None:
        print("Plus aucun utilisateur en attente dans D1.")
        return False

    try:
        r = signup(user)
    except requests.RequestException as e:
        print(f"[{user['email']}] erreur réseau : {e}")
        return True  # on réessaiera au prochain tour, l'utilisateur reste "pending"

    if r.ok:
        mark_registered(user["id"])
        print(f"[OK {r.status_code}] {user['email']} inscrit.")
    else:
        # On ne marque pas : l'utilisateur sera retenté au prochain intervalle.
        snippet = r.text[:300].replace("\n", " ")
        print(f"[ECHEC {r.status_code}] {user['email']} -> {snippet}")
    return True


def main():
    for v, name in [(ACCOUNT_ID, "CF_ACCOUNT_ID"), (DATABASE_ID, "CF_DATABASE_ID"),
                    (API_TOKEN, "CF_API_TOKEN"), (SIGNUP_URL, "SIGNUP_URL")]:
        if not v:
            sys.exit(f"Variable manquante : {name}")

    ensure_tracking_column()

    if "--once" in sys.argv:
        register_next()
        return

    interval = INTERVAL_MINUTES * 60
    print(f"Démarrage : une inscription toutes les {INTERVAL_MINUTES} minutes. "
          f"Ctrl+C pour arrêter.")
    while True:
        more = register_next()
        if not more:
            break
        time.sleep(interval)


if __name__ == "__main__":
    main()