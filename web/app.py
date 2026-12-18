"""
Flask wrapper for tines-preflight.

Exposes a single endpoint that runs the five checks against the embedded
mock fixture and returns both the rendered text report and the structured
JSON. No cluster connection is attempted.
"""

import sys
import os
from dataclasses import asdict

from flask import Flask, jsonify, render_template

# Allow importing the CLI module from the repo root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tines_preflight as tp

# Get the absolute path of the web/ directory
WEB_DIR = os.path.dirname(os.path.abspath(__file__))

# Point Flask to the templates folder (adjust if yours is named differently)
app = Flask(
    __name__,
    template_folder=os.path.join(WEB_DIR, "templates")
)

# app = Flask(__name__)

def run_mock_preflight():
    """Run all checks in mock mode and return (text, report_dict, exit_code)."""
    cfg = tp.load_config("")  # empty path -> defaults only, no YAML needed
    report = tp.Report(
        timestamp=tp.time.strftime("%Y-%m-%dT%H:%M:%SZ", tp.time.gmtime()),
        namespace=cfg.get("namespace", "tines"),
        helm_release=cfg.get("helm_release", "tines"),
    )
    report.results = [
        tp.check_postgres(cfg, mock=True),
        tp.check_worker_replicas(cfg, mock=True),
        tp.check_zero_syncer_lag(cfg, mock=True),
        tp.check_proxy_env(cfg, mock=True),
        tp.check_network_policy(cfg, mock=True),
    ]
    return tp.render_text(report), asdict(report), report.exit_code()


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/run", methods=["POST"])
def run():
    text, report, code = run_mock_preflight()
    return jsonify({"text": text, "report": report, "exit_code": code})


@app.route("/healthz")
def healthz():
    """Lightweight health endpoint for Render's health checks."""
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    # Render injects PORT; default to 5000 locally
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
