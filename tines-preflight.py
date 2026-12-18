#!/usr/bin/env python3
"""
tines-preflight: Self-hosted Tines 3B deployment health check tool.

WHAT THIS DOES:
  A read-only CLI that inspects a Kubernetes cluster running Tines 3B
  self-hosted and validates the operational prerequisites that Tines
  release notes repeatedly flag as upgrade pitfalls:
    - PostgreSQL major version compatibility
    - Helm worker replica count
    - Zero syncer lag
    - Proxy environment variables on worker pods
    - NetworkPolicy presence

  It emits a human-readable report and an optional JSON report, and its
  exit code reflects the worst severity so it can be dropped into CI.

DESIGN PRINCIPLES:
  - Read-only: never mutates the cluster.
  - Fail-soft: if a check cannot run (missing API, no Prometheus), it
    reports "skip" rather than crashing the whole run.
  - Mockable: --mock uses embedded fixture data so the tool can be
    demoed without a real Tines license or cluster.

Usage:
  python tines_preflight.py --mock
  python tines_preflight.py --namespace tines --config config.yaml
  python tines_preflight.py --json-out report.json
"""

import argparse          
import json              
import os                
import sys               
import time              
from dataclasses import dataclass, asdict, field
from typing import Optional

# --- Optional dependencies -------------------------------------------------
# These imports are wrapped in try/except so the tool still runs in --mock
# mode on a machine that doesn't have the Kubernetes client or PyYAML
# installed. Each check that needs a missing dependency denotes it being skipped.
try:
    import yaml
except ImportError:
    yaml = None

try:
    from kubernetes import client, config as k8s_config
except ImportError:
    client = None
    k8s_config = None

try:
    import requests
except ImportError:
    requests = None


# ---------- Data model -----------------------------------------------------
# Two dataclasses keep the report structure explicit and make JSON output
# trivial via asdict(). Using dataclasses instead of dictionaries means the check
# functions have a fixed return shape that the renderer can rely on.

@dataclass
class CheckResult:
    """Result of a single health check."""
    check_id: str          # short stable ID, e.g. "PG-1" — useful in CI logs
    name: str              # human-readable check name
    status: str            # one of: pass | warn | fail | skip
    message: str           # what was observed
    remediation: str = ""  # what to do about it (only shown for warn/fail)
    details: dict = field(default_factory=dict)  # structured data for JSON


@dataclass
class Report:
    """Aggregate report containing all check results."""
    timestamp: str
    namespace: str
    helm_release: str
    results: list = field(default_factory=list)

    def worst_status(self) -> str:
        """
        Return the most severe status across all checks.
        Ordering: pass < skip < warn < fail.
        'skip' is ranked above 'pass' so a run with skipped checks isn't
        silently reported as fully green.
        """
        order = {"pass": 0, "skip": 1, "warn": 2, "fail": 3}
        if not self.results:
            return "skip"
        return max(self.results, key=lambda r: order.get(r.status, 0)).status

    def exit_code(self) -> int:
        """Map worst status to a process exit code for CI integration."""
        return {"pass": 0, "skip": 0, "warn": 1, "fail": 2}.get(self.worst_status(), 0)


# ---------- Mock data ------------------------------------------------------
# Embedded fixture used by --mock. It deliberately contains a mix of
# pass/warn/fail/skip outcomes so the demo shows the full report format:
#   - Postgres 16 < 18        -> FAIL
#   - 1 worker replica < 2    -> WARN
#   - Zero syncer lag 47s>30s -> WARN
#   - one worker missing proxy-> WARN
#   - no NetworkPolicy        -> WARN
MOCK_CLUSTER = {
    "postgres": {"major_version": 16, "deployment": "tines-postgres"},
    "helm": {"release": "tines", "worker_replicas": 1, "chart_version": "10.x"},
    "zero_syncer": {"lag_seconds": 47.3, "pod": "tines-zero-syncer-0"},
    "worker_pods": [
        {"name": "tines-worker-0", "env": {"HTTP_PROXY": "http://proxy:8080", "HTTPS_PROXY": "http://proxy:8080"}},
        {"name": "tines-worker-1", "env": {}},
    ],
    "network_policies": [],
    "prometheus_available": False,
}


# ---------- Helpers --------------------------------------------------------

def load_config(path: str) -> dict:
    """
    Load YAML config if it exists and PyYAML is installed.
    Returns {} on any failure so callers can use .get() with defaults
    and the tool still works with zero configuration.
    """
    if not path or not os.path.exists(path) or yaml is None:
        return {}
    with open(path) as f:
        return yaml.safe_load(f) or {}


def get_k8s_clients():
    """
    Build Kubernetes API clients.
    Tries in-cluster config first (when running inside a pod), then falls
    back to kubeconfig (local development). Raises if neither works; the
    calling check catches that and returns "skip".
    """
    if k8s_config is None or client is None:
        raise RuntimeError("kubernetes python client not installed")
    try:
        k8s_config.load_incluster_config()
    except Exception:
        k8s_config.load_kube_config()
    # Three API surfaces: core (pods), apps (deployments), networking (policies)
    return client.CoreV1Api(), client.AppsV1Api(), client.NetworkingV1Api()


# ---------- Checks ---------------------------------------------------------
# Each check follows the same contract:
#   - read config for thresholds
#   - if mock mode, read from MOCK_CLUSTER
#   - else query the cluster
#   - on any exception, return a "skip" result (never crash the run)
#   - return pass/warn/fail with a message, remediation, and details dict

def check_postgres(cfg: dict, mock: bool) -> CheckResult:
    """PG-1: verify PostgreSQL major version meets the release minimum."""
    min_major = cfg.get("thresholds", {}).get("postgres_min_major", 18)

    if mock:
        # Mock path: read the fixture directly
        major = MOCK_CLUSTER["postgres"]["major_version"]
    else:
        try:
            _, apps, _ = get_k8s_clients()
            ns = cfg.get("namespace", "tines")
            deps = apps.list_namespaced_deployment(ns)
            
            # Find the deployment whose name contains "postgres"
            pg_dep = next((d for d in deps.items if "postgres" in d.metadata.name), None)
            if not pg_dep:
                return CheckResult("PG-1", "PostgreSQL version", "skip",
                                   "No postgres deployment found in namespace", "")
            
            # Pull the container image, e.g. "postgres:16.2", and take the
            # major version from the tag. This is a heuristic; a production
            # tool would query SELECT version() instead.
            image = pg_dep.spec.template.spec.containers[0].image
            tag = image.split(":")[-1]
            major = int(tag.split(".")[0])
        except Exception as e:
            # Any API/auth/parse failure degrades to skip, not crash
            return CheckResult("PG-1", "PostgreSQL version", "skip", f"Unable to inspect: {e}", "")

    if major >= min_major:
        return CheckResult("PG-1", "PostgreSQL version", "pass",
                           f"PostgreSQL major version {major} meets minimum {min_major}", "",
                           {"major": major, "min": min_major})
    return CheckResult("PG-1", "PostgreSQL version", "fail",
                       f"PostgreSQL major version {major} below required {min_major}",
                       "Upgrade PostgreSQL to the required major version before upgrading Tines 3B",
                       {"major": major, "min": min_major})


def check_worker_replicas(cfg: dict, mock: bool) -> CheckResult:
    """HK-1: verify worker deployment has enough replicas for upgrade safety."""
    min_rep = cfg.get("thresholds", {}).get("worker_min_replicas", 2)

    if mock:
        replicas = MOCK_CLUSTER["helm"]["worker_replicas"]
    else:
        try:
            _, apps, _ = get_k8s_clients()
            ns = cfg.get("namespace", "tines")
            deps = apps.list_namespaced_deployment(ns)
            worker = next((d for d in deps.items if "worker" in d.metadata.name), None)
            if not worker:
                return CheckResult("HK-1", "Worker replicas", "skip", "No worker deployment found", "")
            # spec.replicas can be None in some manifests; default to 0
            replicas = worker.spec.replicas or 0
        except Exception as e:
            return CheckResult("HK-1", "Worker replicas", "skip", f"Unable to inspect: {e}", "")

    if replicas >= min_rep:
        return CheckResult("HK-1", "Worker replicas", "pass",
                           f"Worker replicas {replicas} meets minimum {min_rep}", "",
                           {"replicas": replicas, "min": min_rep})
    # This is a WARN rather than FAIL because the deployment still works;
    # it's a recommendation to avoid sync backlog during upgrade.
    return CheckResult("HK-1", "Worker replicas", "warn",
                       f"Worker replicas {replicas} below recommended {min_rep}",
                       "Increase worker replicas in Helm values before upgrade to avoid sync backlog",
                       {"replicas": replicas, "min": min_rep})


def check_zero_syncer_lag(cfg: dict, mock: bool) -> CheckResult:
    """
    ZS-1: verify Zero syncer lag is within threshold.
    Tries Prometheus first; if unreachable, skips rather than failing.
    """
    threshold = cfg.get("thresholds", {}).get("zero_syncer_lag_seconds", 30)
    prom_url = cfg.get("prometheus", {}).get("url")
    query = cfg.get("prometheus", {}).get("zero_syncer_lag_query", "tines_zero_syncer_lag_seconds")
    lag = None
    source = None

    if mock:
        lag = MOCK_CLUSTER["zero_syncer"]["lag_seconds"]
        source = "mock"
    elif prom_url and requests:
        try:
            # Prometheus HTTP API: instant query endpoint
            resp = requests.get(f"{prom_url}/api/v1/query", params={"query": query}, timeout=5)
            data = resp.json()
            results = data.get("data", {}).get("result", [])
            if results:
                # value is [timestamp, "value_string"]
                lag = float(results[0]["value"][1])
                source = "prometheus"
        except Exception:
            # Network/JSON errors leave lag as None -> skip below
            lag = None

    if lag is None:
        return CheckResult("ZS-1", "Zero syncer lag", "skip",
                           "Zero syncer lag metric unavailable (Prometheus unreachable or query returned no data)",
                           "Verify Prometheus scraping of Zero syncer metrics")

    if lag <= threshold:
        return CheckResult("ZS-1", "Zero syncer lag", "pass",
                           f"Zero syncer lag {lag:.1f}s within threshold {threshold}s", "",
                           {"lag_seconds": lag, "threshold": threshold, "source": source})
    return CheckResult("ZS-1", "Zero syncer lag", "warn",
                       f"Zero syncer lag {lag:.1f}s exceeds threshold {threshold}s",
                       "Investigate Zero syncer backlog; consider scaling syncer or checking database latency",
                       {"lag_seconds": lag, "threshold": threshold, "source": source})


def check_proxy_env(cfg: dict, mock: bool) -> CheckResult:
    """
    PX-1: verify HTTP_PROXY/HTTPS_PROXY are set on worker pods.
    Only meaningful when the deployment egresses through a proxy; the check
    can be disabled in config.
    """
    if not cfg.get("checks", {}).get("require_proxy_env_when_enabled", True):
        return CheckResult("PX-1", "Proxy env vars", "skip", "Proxy check disabled in config", "")

    if mock:
        pods = MOCK_CLUSTER["worker_pods"]
    else:
        try:
            core, _, _ = get_k8s_clients()
            ns = cfg.get("namespace", "tines")
            # Label selector targets worker pods specifically
            pod_list = core.list_namespaced_pod(ns, label_selector="app.kubernetes.io/component=worker")
            pods = []
            for p in pod_list.items:
                env = {}
                # A pod can have multiple containers; collect proxy vars from all
                for c in p.spec.containers:
                    for e in (c.env or []):
                        if e.name in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"):
                            env[e.name] = e.value or ""
                pods.append({"name": p.metadata.name, "env": env})
        except Exception as e:
            return CheckResult("PX-1", "Proxy env vars", "skip", f"Unable to inspect pods: {e}", "")

    if not pods:
        return CheckResult("PX-1", "Proxy env vars", "skip", "No worker pods found", "")

    # A pod is considered compliant only if BOTH HTTP and HTTPS proxy are set
    missing = [p["name"] for p in pods if not p["env"].get("HTTP_PROXY") or not p["env"].get("HTTPS_PROXY")]
    if not missing:
        return CheckResult("PX-1", "Proxy env vars", "pass",
                           f"All {len(pods)} worker pods have HTTP_PROXY/HTTPS_PROXY set", "",
                           {"pod_count": len(pods)})
    return CheckResult("PX-1", "Proxy env vars", "warn",
                       f"{len(missing)} of {len(pods)} worker pods missing proxy env vars: {', '.join(missing)}",
                       "Set HTTP_PROXY/HTTPS_PROXY/NO_PROXY on worker pods if egress goes through a proxy",
                       {"missing_pods": missing, "pod_count": len(pods)})


def check_network_policy(cfg: dict, mock: bool) -> CheckResult:
    """NP-1: verify at least one NetworkPolicy exists in the namespace."""
    if not cfg.get("checks", {}).get("require_network_policy", True):
        return CheckResult("NP-1", "NetworkPolicy", "skip", "NetworkPolicy check disabled in config", "")

    if mock:
        policies = MOCK_CLUSTER["network_policies"]
    else:
        try:
            _, _, net = get_k8s_clients()
            ns = cfg.get("namespace", "tines")
            policies = net.list_namespaced_network_policy(ns).items
        except Exception as e:
            return CheckResult("NP-1", "NetworkPolicy", "skip", f"Unable to inspect: {e}", "")

    if policies:
        return CheckResult("NP-1", "NetworkPolicy", "pass",
                           f"{len(policies)} NetworkPolicy object(s) present in namespace", "",
                           {"count": len(policies)})
    return CheckResult("NP-1", "NetworkPolicy", "warn",
                       "No NetworkPolicy found in Tines namespace",
                       "Review Kubernetes network policy changes in the target release; apply required policies before upgrade")


# ---------- Reporting ------------------------------------------------------

def render_text(report: Report) -> str:
    """Render a human-readable report suitable for terminal output."""
    lines = []
    lines.append("=" * 72)
    lines.append(f"tines-preflight report  |  namespace={report.namespace}  release={report.helm_release}")
    lines.append(f"timestamp: {report.timestamp}")
    lines.append("=" * 72)

    for r in report.results:
        # Map status to a fixed-width tag so columns align
        icon = {"pass": "PASS", "warn": "WARN", "fail": "FAIL", "skip": "SKIP"}[r.status]
        lines.append(f"[{icon}] {r.check_id} {r.name}")
        lines.append(f"       {r.message}")
        # Only show remediation for actionable statuses
        if r.remediation and r.status in ("warn", "fail"):
            lines.append(f"       -> {r.remediation}")

    lines.append("-" * 72)
    lines.append(f"Overall: {report.worst_status().upper()}  (exit code {report.exit_code()})")
    lines.append("=" * 72)
    return "\n".join(lines)


# ---------- Entry point ----------------------------------------------------

def main():
    # argparse gives us --config, --namespace, --mock, --json-out
    parser = argparse.ArgumentParser(description="Tines 3B self-hosted preflight health check")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--namespace", help="Override namespace")
    parser.add_argument("--mock", action="store_true", help="Use mock cluster data (no kubeconfig needed)")
    parser.add_argument("--json-out", help="Write JSON report to file")
    args = parser.parse_args()

    # Load config; CLI --namespace overrides the YAML value
    cfg = load_config(args.config)
    if args.namespace:
        cfg["namespace"] = args.namespace

    # Build the report shell; checks are appended below
    report = Report(
        timestamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        namespace=cfg.get("namespace", "tines"),
        helm_release=cfg.get("helm_release", "tines"),
    )

    # Run all checks in order. Each is independent, so a skip in one does
    # not prevent the others from running.
    checks = [
        check_postgres(cfg, args.mock),
        check_worker_replicas(cfg, args.mock),
        check_zero_syncer_lag(cfg, args.mock),
        check_proxy_env(cfg, args.mock),
        check_network_policy(cfg, args.mock),
    ]
    report.results = checks

    # Always print the human-readable report to stdout
    print(render_text(report))

    # Optionally write machine-readable JSON (for Grafana/CI ingestion)
    if args.json_out:
        with open(args.json_out, "w") as f:
            json.dump(asdict(report), f, indent=2)
        print(f"\nJSON report written to {args.json_out}")

    # Exit code reflects worst status: 0=pass/skip, 1=warn, 2=fail
    sys.exit(report.exit_code())


if __name__ == "__main__":
    main()
