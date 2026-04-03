"""
Monday Factory v2 — Dashboard Web (port 5555)
Affiche l'etat du bot, les positions, le P&L en temps reel.
"""

import json
import logging
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from datetime import datetime

logger = logging.getLogger("monday_factory.dashboard")

STATE_FILE = Path("data/state.json")


def _load_state() -> dict:
    """Charge le state.json ou retourne un etat vide."""
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"status": "running", "trades": 0, "pnl_net": 0}


def _html_page(state: dict) -> str:
    """Genere la page HTML du dashboard."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    mode = state.get("mode", "N/A")
    trades = state.get("trades", 0)
    pnl_gross = state.get("pnl_gross", 0)
    pnl_net = state.get("pnl_net", 0)
    capital = state.get("capital", 10000)
    weekly_pnl = state.get("weekly_pnl", 0)
    monthly_pnl = state.get("monthly_pnl", 0)
    positions = state.get("positions", [])

    positions_html = ""
    if positions:
        for p in positions:
            emoji = "+" if p.get("pnl", 0) >= 0 else ""
            positions_html += f"""
            <tr>
                <td>{p.get('pair', '?')}</td>
                <td>{p.get('direction', '?').upper()}</td>
                <td>${p.get('size', 0):.0f}</td>
                <td>{emoji}{p.get('pnl', 0):.2f}</td>
            </tr>"""
    else:
        positions_html = '<tr><td colspan="4">Aucune position ouverte</td></tr>'

    return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta http-equiv="refresh" content="30">
    <title>Monday Factory v2</title>
    <style>
        body {{ font-family: monospace; background: #1a1a2e; color: #e0e0e0; margin: 40px; }}
        h1 {{ color: #00d4ff; }}
        .card {{ background: #16213e; padding: 20px; border-radius: 8px; margin: 10px 0; }}
        .stat {{ display: inline-block; margin: 0 30px; text-align: center; }}
        .stat .value {{ font-size: 28px; font-weight: bold; color: #00d4ff; }}
        .stat .label {{ font-size: 12px; color: #888; }}
        .green {{ color: #00ff88; }}
        .red {{ color: #ff4444; }}
        table {{ width: 100%; border-collapse: collapse; margin-top: 10px; }}
        th, td {{ padding: 8px 12px; text-align: left; border-bottom: 1px solid #333; }}
        th {{ color: #00d4ff; }}
    </style>
</head>
<body>
    <h1>Monday Factory v2</h1>
    <p>Derniere MAJ: {now} | Mode: <strong>{mode}</strong></p>

    <div class="card">
        <div class="stat">
            <div class="value">${capital:,.0f}</div>
            <div class="label">Capital</div>
        </div>
        <div class="stat">
            <div class="value">{trades}</div>
            <div class="label">Trades</div>
        </div>
        <div class="stat">
            <div class="value {'green' if pnl_net >= 0 else 'red'}">${pnl_net:+.2f}</div>
            <div class="label">P&L Net</div>
        </div>
        <div class="stat">
            <div class="value">${weekly_pnl:+.2f}</div>
            <div class="label">Semaine</div>
        </div>
        <div class="stat">
            <div class="value">${monthly_pnl:+.2f}</div>
            <div class="label">Mois</div>
        </div>
    </div>

    <div class="card">
        <h3>Positions ouvertes</h3>
        <table>
            <tr><th>Paire</th><th>Direction</th><th>Taille</th><th>P&L</th></tr>
            {positions_html}
        </table>
    </div>
</body>
</html>"""


class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        state = _load_state()
        if self.path == "/api/state":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(state, indent=2).encode())
        elif self.path == "/api/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status": "ok"}')
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(_html_page(state).encode("utf-8"))

    def log_message(self, format, *args):
        """Silence les logs HTTP par defaut."""
        pass


def start_dashboard(port: int = 5555):
    """Lance le dashboard en arriere-plan."""
    try:
        server = HTTPServer(("0.0.0.0", port), DashboardHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        logger.info(f"Dashboard demarre sur http://0.0.0.0:{port}")
    except Exception as e:
        logger.warning(f"Dashboard non demarre: {e}")
