"""
Tableau de bord local des inscriptions (lecture depuis Cloudflare D1).

Lance un petit serveur web sur http://localhost:8787 qui affiche :
  - le nombre d'inscrits vs en attente,
  - la courbe cumulée des inscriptions dans le temps,
  - la répartition par domaine d'email et par code promo.

Le token Cloudflare reste dans ce script (côté serveur). Le navigateur
n'interroge que ce serveur local, jamais l'API Cloudflare directement.

Prérequis :
    pip install -r requirements.txt

Variables d'environnement (les mêmes que les autres scripts) :
    CF_ACCOUNT_ID, CF_DATABASE_ID, CF_API_TOKEN
    Optionnelles : HOST (défaut 127.0.0.1), PORT (défaut 8787),
    DASHBOARD_PASSWORD (active l'authentification HTTP Basic, utilisateur "admin")

Utilisation :
    python main.py            # puis ouvre http://localhost:8787
    python main.py --port 9000
"""

import base64
import hmac
import json
import os
import sys
from pathlib import Path
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dotenv import load_dotenv
import requests
load_dotenv()

ACCOUNT_ID = os.environ.get("CF_ACCOUNT_ID")
DATABASE_ID = os.environ.get("CF_DATABASE_ID")
API_TOKEN = os.environ.get("CF_API_TOKEN")
TABLE = "users"
CHART_JS = Path(__file__).with_name("static") / "chart.umd.min.js"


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


def compute_stats(rows):
    """Fonction pure : transforme les lignes D1 en données prêtes à tracer."""
    total = len(rows)
    registered = [r for r in rows if r.get("registered_at")]
    done = len(registered)

    # Courbe cumulée dans le temps
    stamps = sorted(r["registered_at"] for r in registered)
    series = [{"t": t, "n": i + 1} for i, t in enumerate(stamps)]

    # Répartitions (sur les inscrits)
    def domain(email):
        return (email or "").split("@")[-1].lower() or "inconnu"

    by_domain = Counter(domain(r.get("email")) for r in registered)
    by_promo = Counter((r.get("promo_code") or "(aucun)") for r in registered)

    return {
        "total": total,
        "done": done,
        "pending": total - done,
        "series": series,
        "by_domain": dict(by_domain),
        "by_promo": dict(by_promo),
    }


def fetch_stats():
    rows = d1_query(
        f"SELECT email, promo_code, registered_at FROM {TABLE}"
    )[0]["results"]
    return compute_stats(rows)


HTML = """<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Inscriptions : tableau de bord</title>
<script src="/chart.js"></script>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body { margin:0; background:#0f1115; color:#e6e8ec;
         font-family: Arial, Helvetica, sans-serif; }
  header { padding:20px 28px; border-bottom:1px solid #222733;
           display:flex; align-items:baseline; gap:16px; }
  h1 { font-size:18px; margin:0; font-weight:700; }
  #updated { color:#8b93a1; font-size:12px; }
  .kpis { display:flex; gap:16px; padding:20px 28px; flex-wrap:wrap; }
  .kpi { background:#161a22; border:1px solid #222733; border-radius:12px;
         padding:16px 20px; min-width:140px; }
  .kpi .v { font-size:30px; font-weight:700; }
  .kpi .l { color:#8b93a1; font-size:12px; text-transform:uppercase;
            letter-spacing:.04em; margin-top:4px; }
  .v.ok { color:#4ade80; } .v.wait { color:#fbbf24; }
  .grid { display:grid; grid-template-columns:2fr 1fr; gap:16px; padding:0 28px 28px; }
  @media (max-width:800px){ .grid { grid-template-columns:1fr; } }
  .card { background:#161a22; border:1px solid #222733; border-radius:12px; padding:18px; }
  .card h2 { font-size:13px; color:#8b93a1; margin:0 0 12px;
             text-transform:uppercase; letter-spacing:.04em; }
  .row { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
  @media (max-width:800px){ .row { grid-template-columns:1fr; } }
  canvas { max-height:320px; }
</style>
</head>
<body>
<header>
  <h1>Inscriptions : évolution</h1>
  <span id="updated"></span>
</header>
<div class="kpis">
  <div class="kpi"><div class="v" id="k-total">–</div><div class="l">Total en base</div></div>
  <div class="kpi"><div class="v ok" id="k-done">–</div><div class="l">Inscrits</div></div>
  <div class="kpi"><div class="v wait" id="k-pending">–</div><div class="l">En attente</div></div>
  <div class="kpi"><div class="v" id="k-pct">–</div><div class="l">Progression</div></div>
</div>
<div class="grid">
  <div class="card"><h2>Inscriptions cumulées dans le temps</h2><canvas id="c-time"></canvas></div>
  <div class="card"><h2>Avancement</h2><canvas id="c-progress"></canvas></div>
</div>
<div class="grid">
  <div class="row" style="grid-column:1 / -1;">
    <div class="card"><h2>Par domaine d'email</h2><canvas id="c-domain"></canvas></div>
    <div class="card"><h2>Par code promo</h2><canvas id="c-promo"></canvas></div>
  </div>
</div>

<script>
const P = { blue:'#60a5fa', green:'#4ade80', amber:'#fbbf24', violet:'#a78bfa',
            pink:'#f472b6', teal:'#2dd4bf', grid:'#222733', text:'#8b93a1' };
Chart.defaults.color = P.text;
Chart.defaults.borderColor = P.grid;
Chart.defaults.font.family = 'Arial, Helvetica, sans-serif';

let charts = {};
function line(id, cfg){ if(charts[id]) charts[id].destroy(); charts[id]=new Chart(document.getElementById(id), cfg); }

async function tick(){
  let d;
  try { d = await (await fetch('/data')).json(); }
  catch(e){ document.getElementById('updated').textContent = 'erreur de connexion au serveur local'; return; }
  if(d.error){ document.getElementById('updated').textContent = 'Erreur D1 : ' + d.error; return; }

  document.getElementById('k-total').textContent = d.total;
  document.getElementById('k-done').textContent = d.done;
  document.getElementById('k-pending').textContent = d.pending;
  document.getElementById('k-pct').textContent =
      d.total ? Math.round(100*d.done/d.total) + '%' : '0%';
  document.getElementById('updated').textContent =
      'mis à jour ' + new Date().toLocaleTimeString('fr-FR');

  line('c-time', {
    type:'line',
    data:{ labels:d.series.map(p=>p.t),
           datasets:[{ label:'Inscrits cumulés', data:d.series.map(p=>p.n),
             borderColor:P.green, backgroundColor:'rgba(74,222,128,.15)',
             fill:true, tension:.25, pointRadius:0, borderWidth:2 }] },
    options:{ responsive:true, plugins:{legend:{display:false}},
      scales:{ x:{ ticks:{maxTicksLimit:8, maxRotation:0}, grid:{display:false} },
               y:{ beginAtZero:true, grid:{color:P.grid} } } }
  });

  line('c-progress', {
    type:'doughnut',
    data:{ labels:['Inscrits','En attente'],
           datasets:[{ data:[d.done,d.pending],
             backgroundColor:[P.green,'#2b3240'], borderWidth:0 }] },
    options:{ responsive:true, cutout:'68%', plugins:{legend:{position:'bottom'}} }
  });

  const dk = Object.keys(d.by_domain), dv = Object.values(d.by_domain);
  line('c-domain', {
    type:'bar',
    data:{ labels:dk, datasets:[{ data:dv, backgroundColor:P.blue, borderWidth:0 }] },
    options:{ responsive:true, plugins:{legend:{display:false}},
      scales:{ x:{grid:{display:false}}, y:{beginAtZero:true, grid:{color:P.grid}} } }
  });

  const pk = Object.keys(d.by_promo), pv = Object.values(d.by_promo);
  line('c-promo', {
    type:'bar',
    data:{ labels:pk, datasets:[{ data:pv, backgroundColor:P.violet, borderWidth:0 }] },
    options:{ indexAxis:'y', responsive:true, plugins:{legend:{display:false}},
      scales:{ x:{beginAtZero:true, grid:{color:P.grid}}, y:{grid:{display:false}} } }
  });
}
tick();
setInterval(tick, 15000);   // rafraîchit toutes les 15 s
</script>
</body>
</html>
"""


PASSWORD = os.environ.get("DASHBOARD_PASSWORD")


class Handler(BaseHTTPRequestHandler):
    def _authorized(self):
        if not PASSWORD:
            return True
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            try:
                _, _, given = base64.b64decode(header[6:]).decode().partition(":")
            except ValueError:
                return False
            return hmac.compare_digest(given.encode(), PASSWORD.encode())
        return False

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] == "/cron":
            from lancer import handle_cron
            handle_cron(self)
        elif os.environ.get("VERCEL") and not PASSWORD:
            self._send(503, b"DASHBOARD_PASSWORD manquant", "text/plain")
        elif self.path == "/health":
            self._send(200, b"ok", "text/plain")
        elif not self._authorized():
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Tableau de bord"')
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path.startswith("/data"):
            try:
                body = json.dumps(fetch_stats()).encode()
            except Exception as e:
                body = json.dumps({"error": str(e)}).encode()
            self._send(200, body, "application/json; charset=utf-8")
        elif self.path == "/chart.js":
            self._send(200, CHART_JS.read_bytes(), "application/javascript; charset=utf-8")
        elif self.path in ("/", "/index.html"):
            self._send(200, HTML.encode(), "text/html; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain")

    def log_message(self, *a):
        pass  # silence les logs par requête


def main():
    for v, name in [(ACCOUNT_ID, "CF_ACCOUNT_ID"), (DATABASE_ID, "CF_DATABASE_ID"),
                    (API_TOKEN, "CF_API_TOKEN")]:
        if not v:
            sys.exit(f"Variable manquante : {name}")
    port = int(os.environ.get("PORT", 8787))
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    host = os.environ.get("HOST", "127.0.0.1")
    if host != "127.0.0.1" and not PASSWORD:
        sys.exit("Définis DASHBOARD_PASSWORD pour exposer le tableau de bord hors de localhost.")
    print(f"Tableau de bord sur http://{host}:{port}  (Ctrl+C pour arrêter)")
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()