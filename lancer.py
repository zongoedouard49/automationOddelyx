"""
Lance ensemble le tableau de bord (main.py) et les inscriptions (sinup.py).

    python lancer.py                 # tableau de bord + inscriptions
    python lancer.py --once          # tableau de bord + une seule inscription
    python lancer.py --port 9000

Sur Vercel, main.Handler sert le tableau de bord et délègue /cron à
handle_cron (CRON_SECRET) : une inscription par appel.

Les inscriptions ne démarrent que si SIGNUP_URL est défini et ne vise pas
la production (oddelyx.com). Sinon, seul le tableau de bord est lancé.
Ctrl+C arrête les deux.
"""

import hmac
import os
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.parse import urlsplit

import main
import sinup

PRODUCTION_HOSTS = {"oddelyx.com", "www.oddelyx.com"}


def signup_blocked_reason():
    if not sinup.SIGNUP_URL:
        return "SIGNUP_URL n'est pas défini"
    if (urlsplit(sinup.SIGNUP_URL).hostname or "").lower() in PRODUCTION_HOSTS:
        return "SIGNUP_URL vise la production, utilise un environnement de test"
    return None


def handle_cron(h):
    """Route /cron : une inscription par appel (Vercel Cron ou planificateur externe)."""
    secret = os.environ.get("CRON_SECRET")
    if not secret:
        return h._send(503, b"CRON_SECRET manquant", "text/plain")
    given = h.headers.get("Authorization", "").removeprefix("Bearer ")
    if not hmac.compare_digest(given.encode(), secret.encode()):
        return h._send(401, b"unauthorized", "text/plain")
    reason = signup_blocked_reason()
    if reason:
        return h._send(409, reason.encode(), "text/plain; charset=utf-8")
    try:
        sinup.ensure_tracking_column()
        more = sinup.register_next()
    except Exception as e:
        return h._send(500, str(e).encode(), "text/plain; charset=utf-8")
    h._send(200, b"ok" if more else b"termine", "text/plain")


Handler = main.Handler


def start_dashboard(port):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Tableau de bord sur http://localhost:{port}")
    return server


def idle():
    while True:
        time.sleep(3600)


def run():
    port = int(os.environ.get("PORT", 8787))
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    start_dashboard(port)

    reason = signup_blocked_reason()
    if reason:
        print(f"Inscriptions non lancées : {reason}.")
    else:
        sinup.main()
        print("Inscriptions terminées.")
    idle()


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        print("Arrêt.")
