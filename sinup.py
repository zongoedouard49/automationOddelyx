
import os
import sys
import time
import json

import requests
from dotenv import load_dotenv

import users
from d1 import ACCOUNT_ID, API_TOKEN, DATABASE_ID, d1_query

load_dotenv()

SIGNUP_URL = os.environ.get("SIGNUP_URL")
TURNSTILE_TOKEN = os.environ.get("TURNSTILE_TOKEN", "")
SIGNUP_COOKIE = os.environ.get("SIGNUP_COOKIE", "")
SIGNUP_NEXT = os.environ.get("SIGNUP_NEXT", "/boule")
INTERVAL_MINUTES = float(os.environ.get("INTERVAL_MINUTES", "7"))
FORM_DELAY_SECONDS = float(os.environ.get("FORM_DELAY_SECONDS", "6"))

TABLE = "users"


# --- Accès D1 ----------------------------------------------------------------
def ensure_tracking_column():
    users.ensure_schema()


def next_pending_user():
    """Prochain utilisateur à inscrire : les moins essayés d'abord, hors échecs définitifs."""
    rows = d1_query(
        f"SELECT id, nom, prenom, password, email, promo_code, username "
        f"FROM {TABLE} WHERE registered_at IS NULL AND attempts < ? "
        f"ORDER BY attempts, id LIMIT 1",
        [users.MAX_ATTEMPTS],
    )[0]["results"]
    return rows[0] if rows else None


def mark_registered(user_id):
    d1_query(
        f"UPDATE {TABLE} SET registered_at = datetime('now'), last_error = NULL, "
        f"last_attempt_at = datetime('now') WHERE id = ?",
        [user_id],
    )


def mark_failed(user_id, reason):
    d1_query(
        f"UPDATE {TABLE} SET attempts = attempts + 1, last_error = ?, "
        f"last_attempt_at = datetime('now') WHERE id = ?",
        [reason[:300], user_id],
    )


def failure_reason(response):
    """Raison lisible d'un refus du serveur d'inscription."""
    detail = ""
    try:
        body = response.json()
        detail = " : ".join(str(body[k]) for k in ("error", "message") if body.get(k))
    except ValueError:
        detail = response.text[:200].replace("\n", " ").strip()
    return f"HTTP {response.status_code}" + (f" {detail}" if detail else "")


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

    if not users.signups_enabled():
        print("Inscriptions arrêtées : démarre-les depuis le tableau de bord.")
        return True

    user = next_pending_user()
    if user is None:
        print("Plus aucun utilisateur en attente dans D1.")
        return False

    try:
        r = signup(user)
    except requests.RequestException as e:
        mark_failed(user["id"], f"Erreur réseau : {type(e).__name__}")
        print(f"[{user['email']}] erreur réseau : {e}")
        return True

    if r.ok:
        mark_registered(user["id"])
        print(f"[OK {r.status_code}] {user['email']} inscrit.")
    else:
        reason = failure_reason(r)
        mark_failed(user["id"], reason)
        print(f"[ECHEC] {user['email']} -> {reason}")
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