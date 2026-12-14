"""Accès à la base Cloudflare D1 via l'API REST."""

import os

import requests
from dotenv import load_dotenv

load_dotenv()

ACCOUNT_ID = os.environ.get("CF_ACCOUNT_ID")
DATABASE_ID = os.environ.get("CF_DATABASE_ID")
API_TOKEN = os.environ.get("CF_API_TOKEN")


def d1_query(sql, params=None):
    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}"
        f"/d1/database/{DATABASE_ID}/query"
    )
    headers = {"Authorization": f"Bearer {API_TOKEN}", "Content-Type": "application/json"}
    payload = {"sql": sql}
    if params:
        payload["params"] = params
    r = requests.post(url, headers=headers, json=payload, timeout=30)
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError(f"Réponse D1 invalide ({r.status_code})")
    if not (r.ok and data.get("success")):
        raise RuntimeError(f"Erreur D1 ({r.status_code}) : {data.get('errors') or r.text}")
    return data["result"]
