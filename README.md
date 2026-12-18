# Product Requirements Document (tines-preflight)

1. Purpose
 
Providing a pre-upgrade and ongoing health validation tool for Tines 3B self-hosted deployments. The tool presents configuration and runtime risks that Tines release notes repeatedly flag as operational pitfalls (PostgreSQL major version compatibility, Helm worker replica counts, Zero syncer lag, proxy environment variables, Kubernetes network policy changes), so platform teams can catch issues before they cause failed upgrades or degraded sync.

2. Problem Statement

Tines 3B self-hosted release notes are dense with operational prerequisites that are easy to miss: PostgreSQL 18 upgrade requirements, Helm chart worker replica adjustments, Zero syncer lag timeouts, proxy environment variable requirements, and rolling upgrade compatibility. Platform teams currently discover these issues during or after an upgrade, leading to failed deployments, sync lag, or rollback work. There is no lightweight, preflight-style validation tool that checks a deployment against these known prerequisites.

3. Target Users

-> Platform/DevOps engineers operating Tines 3B self-hosted in Kubernetes.

-> SREs responsible for upgrade planning and incident triaging.

-> Entry-level automation engineers (the role this prototype is designed to demonstrate fitness for).

## Live demo

https://tines-preflight-demo.onrender.com

> **Note:** the demo runs against embedded fixture data (no cluster connection).
> Free-tier hosting spins down after inactivity, so the first load may take 30 seconds to execute.

## Running the web demo locally

    pip install -r web/requirements.txt
    python web/app.py
    # open http://localhost:5000

## Deploying to Render

1. Push this repo to GitHub.
2. In Render: New → Blueprint → select the repo → apply `render.yaml`.
3. Render builds with `web/requirements.txt` and starts gunicorn.
4. Replace the demo URL above with your assigned `*.onrender.com` URL.

## Against a real cluster (CLI)

    pip install kubernetes pyyaml requests
    python tines_preflight.py --config config.yaml --namespace tines
