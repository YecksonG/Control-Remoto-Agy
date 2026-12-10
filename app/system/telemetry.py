from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_LOADAVG_PATH = Path("/proc/loadavg")
DEFAULT_MEMINFO_PATH = Path("/proc/meminfo")
DEFAULT_THERMAL_DIR = Path("/sys/class/thermal")
DEFAULT_USAGE_CACHE_DIR = Path("~/.cache/omarchy/agent-usage")


@dataclass(frozen=True)
class TelemetryPaths:
    """Configurable filesystem paths for system telemetry collection."""

    loadavg_path: Path = DEFAULT_LOADAVG_PATH
    meminfo_path: Path = DEFAULT_MEMINFO_PATH
    thermal_dir: Path = DEFAULT_THERMAL_DIR
    usage_cache_dir: Path = DEFAULT_USAGE_CACHE_DIR


def _read_cpu_load(loadavg_path: Path) -> dict[str, float] | None:
    if not loadavg_path.is_file():
        return None
    try:
        raw = loadavg_path.read_text(encoding="utf-8").strip()
        parts = raw.split()
        if len(parts) < 3:
            return None
        return {
            "load_1m": float(parts[0]),
            "load_5m": float(parts[1]),
            "load_15m": float(parts[2]),
        }
    except (OSError, ValueError):
        return None


def _read_memory_info(meminfo_path: Path) -> dict[str, float | int] | None:
    if not meminfo_path.is_file():
        return None
    try:
        values_kb: dict[str, int] = {}
        for line in meminfo_path.read_text(encoding="utf-8").splitlines():
            if ":" not in line:
                continue
            key, rest = line.split(":", 1)
            tokens = rest.strip().split()
            if not tokens:
                continue
            try:
                values_kb[key.strip()] = int(tokens[0])
            except ValueError:
                continue

        total_kb = values_kb.get("MemTotal")
        if total_kb is None or total_kb <= 0:
            return None

        available_kb = values_kb.get("MemAvailable")
        if available_kb is None:
            available_kb = values_kb.get("MemFree", 0)

        used_kb = max(0, total_kb - available_kb)
        total_mb = round(total_kb / 1024, 1)
        available_mb = round(available_kb / 1024, 1)
        used_mb = round(used_kb / 1024, 1)
        used_percent = round((used_kb / total_kb) * 100, 1)
        return {
            "total_mb": total_mb,
            "available_mb": available_mb,
            "used_mb": used_mb,
            "used_percent": used_percent,
        }
    except OSError:
        return None


def _read_thermal(thermal_dir: Path) -> dict[str, float | str | None]:
    if not thermal_dir.is_dir():
        return {"temp_c": None, "source": None}

    pkg_temp: float | None = None
    max_temp: float | None = None
    max_source: str | None = None

    try:
        zones = sorted(thermal_dir.glob("thermal_zone*"))
    except OSError:
        return {"temp_c": None, "source": None}

    for zone in zones:
        temp_file = zone / "temp"
        if not temp_file.is_file():
            continue
        try:
            raw_temp = temp_file.read_text(encoding="utf-8").strip()
            millidegrees = int(raw_temp)
        except (OSError, ValueError):
            continue

        temp_c = round(millidegrees / 1000.0, 1)
        type_file = zone / "type"
        zone_type = zone.name
        if type_file.is_file():
            try:
                parsed_type = type_file.read_text(encoding="utf-8").strip()
                if parsed_type:
                    zone_type = parsed_type
            except OSError:
                pass

        if zone_type == "x86_pkg_temp":
            pkg_temp = temp_c
            break

        if temp_c > 0 and (max_temp is None or temp_c > max_temp):
            max_temp = temp_c
            max_source = zone_type

    if pkg_temp is not None:
        return {"temp_c": pkg_temp, "source": "x86_pkg_temp"}
    return {"temp_c": max_temp, "source": max_source}


def _read_agent_usage(usage_cache_dir: Path) -> dict[str, Any]:
    resolved_dir = usage_cache_dir.expanduser()
    limits: dict[str, dict[str, Any]] = {}
    scans: dict[str, dict[str, Any]] = {}

    if not resolved_dir.is_dir():
        return {"limits": limits, "scans": scans}

    try:
        json_files = sorted(resolved_dir.glob("*.json"))
    except OSError:
        return {"limits": limits, "scans": scans}

    for path in json_files:
        name = path.name
        if "-limits-" in name:
            provider = name.split("-limits-", 1)[0]
            kind = "limits"
            ts_key = "fetchedAtMs"
        elif "-scan-" in name:
            provider = name.split("-scan-", 1)[0]
            kind = "scans"
            ts_key = "scannedAtMs"
        else:
            continue

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue

        if not isinstance(data, dict):
            continue

        ts_val = data.get(ts_key, 0)
        ts = int(ts_val) if isinstance(ts_val, (int, float)) else 0

        if kind == "limits":
            prev = limits.get(provider)
            if prev is not None and prev.get("_ts", -1) > ts:
                continue
            limits[provider] = {
                "_ts": ts,
                "fetched_at_ms": ts,
                "limits": data.get("limits", []),
                "plan_label": data.get("planLabel") or data.get("tierLabel") or "",
                "no_plan": bool(data.get("noPlan", False)),
                "available": data.get("available"),
                "unlimited": data.get("unlimited"),
                "used": data.get("used"),
                "entitlement": data.get("entitlement"),
                "resets_at": data.get("resetsAt"),
                "stale": bool(data.get("stale", False)),
            }
        else:
            prev = scans.get(provider)
            if prev is not None and prev.get("_ts", -1) > ts:
                continue
            stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
            scans[provider] = {
                "_ts": ts,
                "scanned_at_ms": ts,
                "scan_date": data.get("scanDate", ""),
                "today_prompts": stats.get("todayPrompts", 0),
                "today_sessions": stats.get("todaySessions", 0),
                "today_total_tokens": stats.get("todayTotalTokens", 0),
                "total_prompts": stats.get("totalPrompts", 0),
                "total_sessions": stats.get("totalSessions", 0),
                "active_days": stats.get("activeDays", 0),
            }

    for entry in limits.values():
        entry.pop("_ts", None)
    for entry in scans.values():
        entry.pop("_ts", None)

    return {"limits": limits, "scans": scans}


def collect_telemetry_sync(paths: TelemetryPaths | None = None) -> dict[str, Any]:
    """Read system telemetry synchronously (intended to be called via `asyncio.to_thread`)."""
    cfg = paths or TelemetryPaths()
    return {
        "cpu": _read_cpu_load(cfg.loadavg_path),
        "memory": _read_memory_info(cfg.meminfo_path),
        "thermal": _read_thermal(cfg.thermal_dir),
        "agent_usage": _read_agent_usage(cfg.usage_cache_dir),
    }


async def collect_telemetry(paths: TelemetryPaths | None = None) -> dict[str, Any]:
    """Collect CPU load, RAM, thermal sensor, and omarchy agent usage asynchronously."""
    return await asyncio.to_thread(collect_telemetry_sync, paths)
