"""
Tableau de bord local des inscriptions (lecture depuis Cloudflare D1).

Lance un petit serveur web sur http://localhost:8787 qui affiche :
  - le nombre d'inscrits vs en attente,
  - la courbe cumulée des inscriptions dans le temps,
  - la répartition par domaine d'email.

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
from collections import Counter
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import users
from d1 import ACCOUNT_ID, API_TOKEN, DATABASE_ID, d1_query

TABLE = "users"
ACTIVE_WINDOW_SECONDS = 900
MAX_BODY_BYTES = 4 * 1024 * 1024
STATIC = Path(__file__).with_name("static")
CHART_JS = STATIC / "chart.umd.min.js"
SETTINGS_HTML = STATIC / "parametres.html"


def parse_stamp(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def mask_email(email):
    name, _, domain = (email or "").partition("@")
    return f"{name[:2]}***@{domain}" if domain else "inconnu"


def compute_stats(rows, now=None):
    """Fonction pure : transforme les lignes D1 en données prêtes à tracer."""
    now = now or datetime.now(timezone.utc)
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

    # Activité des inscriptions
    dated = sorted(
        ((parse_stamp(r["registered_at"]), r) for r in registered),
        key=lambda x: x[0] or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    dated = [(t, r) for t, r in dated if t]
    ages = [(now - t).total_seconds() for t, _ in dated]
    last_age = ages[0] if ages else None
    if total - done == 0 and done:
        state = "done"
    elif last_age is None:
        state = "none"
    elif last_age <= ACTIVE_WINDOW_SECONDS:
        state = "active"
    else:
        state = "idle"

    failed = sum(
        1 for r in rows
        if not r.get("registered_at") and (r.get("attempts") or 0) >= users.MAX_ATTEMPTS
    )
    return {
        "total": total,
        "done": done,
        "pending": total - done,
        "failed": failed,
        "series": series,
        "by_domain": dict(by_domain),
        "state": state,
        "last_age": last_age,
        "last_hour": sum(1 for a in ages if a <= 3600),
        "last_day": sum(1 for a in ages if a <= 86400),
        "recent": [
            {"t": r["registered_at"], "email": mask_email(r.get("email")),
             "promo": r.get("promo_code") or ""}
            for _, r in dated[:8]
        ],
    }


def fetch_stats():
    users.ensure_schema()
    enabled = users.signups_enabled()
    rows = d1_query(
        f"SELECT email, promo_code, registered_at, attempts FROM {TABLE}"
    )[0]["results"]
    stats = compute_stats(rows)
    stats["enabled"] = enabled
    if not enabled:
        stats["state"] = "stopped"
    return stats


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
  .link { color:#e6e8ec; font:inherit; font-size:13px; text-decoration:none; background:transparent;
          border:1px solid #2b3240; border-radius:8px; padding:7px 14px; cursor:pointer; }
  .link:hover { background:#1c212b; }
  .toggle { margin-left:auto; }
  .toggle.start { background:#4ade80; border-color:#4ade80; color:#0b0d12; font-weight:700; }
  .toggle.start:hover { background:#6ee7a0; }
  .toggle:disabled { opacity:.5; cursor:default; }
  .v.ok { color:#4ade80; } .v.wait { color:#fbbf24; } .v.off { color:#f87171; }
  .kpi .v.sm { font-size:20px; line-height:36px; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th { text-align:left; color:#8b93a1; font-weight:400; padding:0 0 8px; }
  td { padding:7px 0; border-top:1px solid #222733; }
  td:last-child, th:last-child { text-align:right; }
  .grid { display:grid; grid-template-columns:2fr 1fr; gap:16px; padding:0 28px 28px; }
  @media (max-width:800px){ .grid { grid-template-columns:1fr; } }
  .card { background:#161a22; border:1px solid #222733; border-radius:12px; padding:18px; }
  .card h2 { font-size:13px; color:#8b93a1; margin:0 0 12px;
             text-transform:uppercase; letter-spacing:.04em; }
  canvas { max-height:320px; }
</style>
</head>
<body>
<header>
  <h1>Inscriptions : évolution</h1>
  <span id="updated"></span>
  <button id="toggle" class="link toggle" disabled>Inscriptions</button>
  <a href="/parametres" class="link nav">Paramètres</a>
</header>
<div class="kpis">
  <div class="kpi"><div class="v" id="k-total">–</div><div class="l">Total en base</div></div>
  <div class="kpi"><div class="v ok" id="k-done">–</div><div class="l">Inscrits</div></div>
  <div class="kpi"><div class="v wait" id="k-pending">–</div><div class="l">En attente</div></div>
  <div class="kpi"><div class="v" id="k-pct">–</div><div class="l">Progression</div></div>
  <div class="kpi"><div class="v" id="k-failed">–</div><div class="l">Échecs</div></div>
  <div class="kpi"><div class="v" id="k-state">–</div><div class="l">Inscriptions</div></div>
  <div class="kpi"><div class="v" id="k-last">–</div><div class="l">Dernière inscription</div></div>
  <div class="kpi"><div class="v" id="k-hour">–</div><div class="l">Dernière heure</div></div>
  <div class="kpi"><div class="v" id="k-day">–</div><div class="l">24 heures</div></div>
</div>
<div class="grid">
  <div class="card"><h2>Inscriptions cumulées dans le temps</h2><canvas id="c-time"></canvas></div>
  <div class="card"><h2>Avancement</h2><canvas id="c-progress"></canvas></div>
</div>
<div class="grid">
  <div class="card" style="grid-column:1 / -1;"><h2>Dernières inscriptions</h2>
    <table><thead><tr><th>Date (UTC)</th><th>Email</th><th>Code promo</th></tr></thead>
    <tbody id="recent"></tbody></table></div>
</div>
<div class="grid">
  <div class="card" style="grid-column:1 / -1;"><h2>Par domaine d'email</h2><canvas id="c-domain"></canvas></div>
</div>

<script>
const P = { blue:'#60a5fa', green:'#4ade80', amber:'#fbbf24', violet:'#a78bfa',
            pink:'#f472b6', teal:'#2dd4bf', grid:'#222733', text:'#8b93a1' };
Chart.defaults.color = P.text;
Chart.defaults.borderColor = P.grid;
Chart.defaults.font.family = 'Arial, Helvetica, sans-serif';

let charts = {};
function line(id, cfg){ if(charts[id]) charts[id].destroy(); charts[id]=new Chart(document.getElementById(id), cfg); }

let enabled = false;

document.getElementById('toggle').onclick = async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    const res = await fetch('/api/signups', { method:'POST',
      headers:{ 'Content-Type':'application/json', 'X-Requested-With':'fetch' },
      body: JSON.stringify({ enabled: !enabled }) });
    if (!res.ok) throw new Error((await res.json()).error || ('Erreur ' + res.status));
  } catch (err) {
    document.getElementById('updated').textContent = 'Erreur : ' + err.message;
    btn.disabled = false;
    return;
  }
  tick();
};

function ago(sec){
  if (sec < 60) return 'il y a ' + Math.round(sec) + ' s';
  if (sec < 3600) return 'il y a ' + Math.round(sec/60) + ' min';
  if (sec < 86400) return 'il y a ' + Math.round(sec/3600) + ' h';
  return 'il y a ' + Math.round(sec/86400) + ' j';
}

async function tick(){
  let d;
  try { d = await (await fetch('/data')).json(); }
  catch(e){ document.getElementById('updated').textContent = 'erreur de connexion au serveur local'; return; }
  if(d.error){ document.getElementById('updated').textContent = 'Erreur D1 : ' + d.error; return; }

  document.getElementById('k-total').textContent = d.total;
  document.getElementById('k-done').textContent = d.done;
  document.getElementById('k-pending').textContent = d.pending;
  const kf = document.getElementById('k-failed');
  kf.textContent = d.failed; kf.className = 'v ' + (d.failed ? 'off' : 'ok');
  document.getElementById('k-pct').textContent =
      d.total ? Math.round(100*d.done/d.total) + '%' : '0%';
  enabled = d.enabled;
  const tg = document.getElementById('toggle');
  tg.textContent = enabled ? 'Arrêter les inscriptions' : 'Démarrer les inscriptions';
  tg.classList.toggle('start', !enabled);
  tg.disabled = false;
  const st = { active:['Actives','ok'], idle:["À l'arrêt",'off'], stopped:['Arrêtées','wait'],
               none:['Aucune','wait'], done:['Terminées','ok'] }[d.state];
  const ks = document.getElementById('k-state');
  ks.textContent = st[0]; ks.className = 'v sm ' + st[1];
  const kl = document.getElementById('k-last');
  kl.textContent = d.last_age === null ? 'aucune' : ago(d.last_age);
  kl.classList.add('sm');
  document.getElementById('k-hour').textContent = d.last_hour;
  document.getElementById('k-day').textContent = d.last_day;
  const body = document.getElementById('recent');
  body.replaceChildren(...d.recent.map(r => {
    const tr = document.createElement('tr');
    for (const v of [r.t, r.email, r.promo || '(aucun)']) {
      const td = document.createElement('td'); td.textContent = v; tr.append(td);
    }
    return tr;
  }));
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

    def _json(self, code, payload):
        self._send(code, json.dumps(payload).encode(), "application/json; charset=utf-8")

    def _guard(self):
        """Refuse la requête (et répond) si elle n'est pas autorisée. True si elle peut continuer."""
        if os.environ.get("VERCEL") and not PASSWORD:
            self._send(503, b"DASHBOARD_PASSWORD manquant", "text/plain")
            return False
        if not self._authorized():
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Tableau de bord"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        return True

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/cron":
            from lancer import handle_cron
            return handle_cron(self)
        if url.path == "/health" and not (os.environ.get("VERCEL") and not PASSWORD):
            return self._send(200, b"ok", "text/plain")
        if not self._guard():
            return
        if url.path == "/data":
            try:
                self._json(200, fetch_stats())
            except Exception as e:
                self._json(200, {"error": str(e)})
        elif url.path == "/api/users":
            args = parse_qs(url.query)
            try:
                self._json(200, users.list_users(
                    args.get("status", ["all"])[0],
                    args.get("q", [""])[0],
                    args.get("page", ["1"])[0],
                ))
            except Exception as e:
                self._json(500, {"error": str(e)})
        elif url.path == "/chart.js":
            self._send(200, CHART_JS.read_bytes(), "application/javascript; charset=utf-8")
        elif url.path in ("/", "/index.html"):
            self._send(200, HTML.encode(), "text/html; charset=utf-8")
        elif url.path == "/parametres":
            self._send(200, SETTINGS_HTML.read_bytes(), "text/html; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        path = urlsplit(self.path).path
        if not self._guard():
            return
        if self.headers.get("X-Requested-With") != "fetch":
            return self._json(403, {"error": "En-tête X-Requested-With manquant"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            return self._json(413, {"error": "Fichier trop volumineux (4 Mo maximum)"})
        body = self.rfile.read(length)
        try:
            if path == "/api/users":
                payload = users.add_users([(1, users.record_from_json(json.loads(body)))])
            elif path == "/api/users/import":
                payload = users.add_users(users.parse_excel(body))
            elif path == "/api/users/retry":
                payload = users.retry_user(json.loads(body)["id"])
            elif path == "/api/users/delete":
                payload = users.delete_user(json.loads(body)["id"])
            elif path == "/api/signups":
                payload = users.set_signups_enabled(bool(json.loads(body)["enabled"]))
            else:
                return self._json(404, {"error": "introuvable"})
        except (ValueError, KeyError, TypeError) as e:
            return self._json(400, {"error": str(e) or "Requête invalide"})
        except Exception as e:
            return self._json(500, {"error": str(e)})
        self._json(200, payload)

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