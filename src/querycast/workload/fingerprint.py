"""Record what hardware and configuration the measurements came from.

Latency depends on the machine and on Postgres settings, so a dataset is only meaningful together
with this fingerprint. `hardware_id` is a short hash of the parts that affect timing; rows with
different ids should not be mixed when training without care.
"""

import hashlib
import json
import os
import platform
import subprocess  # noqa: S404  (fixed git commands only, no user input)
import sys
from typing import Any

import numpy
import polars
import psycopg

PLANNER_SETTINGS = [
    "shared_buffers",
    "work_mem",
    "effective_cache_size",
    "maintenance_work_mem",
    "random_page_cost",
    "seq_page_cost",
    "effective_io_concurrency",
    "max_parallel_workers_per_gather",
    "max_parallel_workers",
    "jit",
    "default_statistics_target",
]


def _server_host(conn: psycopg.Connection) -> dict[str, Any]:
    """CPU and memory as the database server sees them (needs superuser; best effort)."""
    info: dict[str, Any] = {}
    try:
        cpuinfo = conn.execute("SELECT pg_read_file('/proc/cpuinfo')").fetchone()[0]
        models = [ln.split(":", 1)[1].strip() for ln in cpuinfo.splitlines() if "model name" in ln]
        info["cpu_model"] = models[0] if models else None
        info["cpu_count"] = len(models) or None
        meminfo = conn.execute("SELECT pg_read_file('/proc/meminfo')").fetchone()[0]
        for ln in meminfo.splitlines():
            if ln.startswith("MemTotal:"):
                info["mem_total_kb"] = int(ln.split()[1])
    except psycopg.Error:
        if not conn.autocommit:
            conn.rollback()
        info["note"] = "host details unavailable (not superuser?)"
    return info


def _run_git(*args: str) -> str:
    cmd = ["git", *args]  # fixed arguments, resolved from PATH
    out = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=10)  # noqa: S603
    return out.stdout.strip()


def git_info() -> dict[str, Any]:
    try:
        return {
            "commit": _run_git("rev-parse", "HEAD"),
            "dirty": bool(_run_git("status", "--porcelain")),
        }
    except (OSError, subprocess.SubprocessError):
        return {"commit": None, "dirty": None}


def collect_fingerprint(admin_conn: psycopg.Connection) -> dict[str, Any]:
    version = admin_conn.execute("SHOW server_version").fetchone()[0]
    settings = dict(
        admin_conn.execute(
            "SELECT name, current_setting(name) FROM pg_settings WHERE name = ANY(%s) "
            "ORDER BY name",
            (PLANNER_SETTINGS,),
        ).fetchall()
    )
    server = {"version": version, "settings": settings, **_server_host(admin_conn)}
    hardware_id = hashlib.sha256(json.dumps(server, sort_keys=True).encode()).hexdigest()[:12]
    return {
        "hardware_id": hardware_id,
        "server": server,
        "client": {
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "cpu_count": os.cpu_count(),
            # The generator's random streams are only guaranteed stable within a numpy version.
            "numpy": numpy.__version__,
            "polars": polars.__version__,
            "psycopg": psycopg.__version__,
        },
        "git": git_info(),
    }


# The settings that change which plan PostgreSQL picks or what it costs. Two servers with the same
# data, statistics and these settings produce the same plans, whatever their CPU and memory.
PLAN_SETTINGS = (
    "default_statistics_target",
    "effective_cache_size",
    "effective_io_concurrency",
    "jit",
    "max_parallel_workers_per_gather",
    "random_page_cost",
    "seq_page_cost",
    "work_mem",
)


def major_version(version: str) -> str:
    """'18.7 (Debian 18.7-1.pgdg13+5)' -> '18'."""
    return version.split()[0].split(".")[0] if version else ""


def describe_server(server: dict[str, Any], label: str | None = None) -> str:
    """Human description of a measurement server, e.g. for the UI."""
    parts = []
    if server.get("cpu_count"):
        parts.append(f"{server['cpu_count']} vCPUs")
    if server.get("cpu_model"):
        parts.append(str(server["cpu_model"]))
    if server.get("mem_total_kb"):
        parts.append(f"{server['mem_total_kb'] / 1024**2:.0f} GB RAM")
    hardware = ", ".join(parts) or "unknown hardware"
    pg = f"PostgreSQL {major_version(server.get('version', ''))}"
    return f"{label} ({hardware}; {pg})" if label else f"{hardware}; {pg}"


def plan_mismatches(reference: dict[str, Any], version: str, settings: dict[str, str]) -> list[str]:
    """Why plans on this server could differ from the reference server's (empty = they match)."""
    out = []
    if major_version(reference.get("version", "")) != major_version(version):
        out.append(
            f"PostgreSQL {major_version(version)} vs {major_version(reference.get('version', ''))}"
        )
    ref = reference.get("settings") or {}
    for name in PLAN_SETTINGS:
        if ref.get(name) != settings.get(name):
            out.append(f"{name} = {settings.get(name)} (reference: {ref.get(name)})")
    return out
