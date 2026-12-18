# Product Requirements Document (tines-preflight)

1. Purpose
 
Providing a pre-upgrade and ongoing health validation tool for Tines 3B self-hosted deployments. The tool presents configuration and runtime risks that Tines release notes repeatedly flag as operational pitfalls (PostgreSQL major version compatibility, Helm worker replica counts, Zero syncer lag, proxy environment variables, Kubernetes network policy changes), so platform teams can catch issues before they cause failed upgrades or degraded sync.

2. Problem Statement

Tines 3B self-hosted release notes are dense with operational prerequisites that are easy to miss: PostgreSQL 18 upgrade requirements, Helm chart worker replica adjustments, Zero syncer lag timeouts, proxy environment variable requirements, and rolling upgrade compatibility. Platform teams currently discover these issues during or after an upgrade, leading to failed deployments, sync lag, or rollback work. There is no lightweight, preflight-style validation tool that checks a deployment against these known prerequisites.

3. Target Users

-> Platform/DevOps engineers operating Tines 3B self-hosted in Kubernetes.

-> SREs responsible for upgrade planning and incident triaging.

-> Entry-level automation engineers (the role this prototype is designed to demonstrate fitness for).
