from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any

ALLOWED_SYSTEM_SERVICES: frozenset[str] = frozenset(
    {"ollama.service", "postgresql.service"}
)
ALLOWED_USER_SERVICES: frozenset[str] = frozenset({"google-drive-5tb.service"})
ALLOWED_SERVICES: frozenset[str] = ALLOWED_SYSTEM_SERVICES | ALLOWED_USER_SERVICES
ALLOWED_ACTIONS: frozenset[str] = frozenset({"start", "stop", "restart"})

DEFAULT_COMMAND_TIMEOUT = 15.0

ServiceRunner = Callable[[list[str]], Awaitable[tuple[int, str, str]]]


class ServiceCommandError(RuntimeError):
    """Raised when an allowlisted systemctl command fails."""


async def default_service_runner(
    cmd: list[str], timeout: float = DEFAULT_COMMAND_TIMEOUT
) -> tuple[int, str, str]:
    """Execute a command asynchronously without a shell and return `(rc, stdout, stderr)`."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(),
            timeout=timeout,
        )
    except TimeoutError as exc:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise ServiceCommandError(f"Timeout ejecutando {' '.join(cmd)}") from exc

    return (
        proc.returncode if proc.returncode is not None else 1,
        stdout_bytes.decode("utf-8", errors="replace").strip(),
        stderr_bytes.decode("utf-8", errors="replace").strip(),
    )


def _validate_unit(unit: str) -> str:
    if unit in ALLOWED_SYSTEM_SERVICES:
        return "system"
    if unit in ALLOWED_USER_SERVICES:
        return "user"
    raise PermissionError(f"Servicio no permitido: {unit}")


def _validate_action(action: str) -> None:
    if action not in ALLOWED_ACTIONS:
        raise ValueError(f"Acción no permitida: {action}")


def build_status_command(unit: str) -> tuple[str, list[str]]:
    """Build exact `systemctl is-active` command for an allowlisted unit."""
    scope = _validate_unit(unit)
    if scope == "system":
        return scope, ["/usr/bin/systemctl", "is-active", unit]
    return scope, ["/usr/bin/systemctl", "--user", "is-active", unit]


def build_action_command(unit: str, action: str) -> tuple[str, list[str]]:
    """Build exact `systemctl` start/stop/restart command for an allowlisted unit."""
    scope = _validate_unit(unit)
    _validate_action(action)
    if scope == "system":
        return scope, ["sudo", "-n", "/usr/bin/systemctl", action, unit]
    return scope, ["/usr/bin/systemctl", "--user", action, unit]


class ServiceManager:
    """Manage allowlisted system and user systemd services."""

    def __init__(self, runner: ServiceRunner | None = None) -> None:
        self._runner = runner or default_service_runner

    async def get_status(self, unit: str) -> dict[str, Any]:
        """Query `is-active` status for a single allowlisted unit."""
        scope, cmd = build_status_command(unit)
        rc, stdout, _stderr = await self._runner(cmd)
        state_text = stdout.splitlines()[0].strip() if stdout else ""
        if not state_text:
            state_text = "active" if rc == 0 else "inactive"
        return {
            "unit": unit,
            "scope": scope,
            "active": rc == 0 and state_text == "active",
            "status": state_text,
        }

    async def list_services(self) -> list[dict[str, Any]]:
        """Return live status for all allowlisted services."""
        ordered_units = sorted(ALLOWED_SYSTEM_SERVICES) + sorted(ALLOWED_USER_SERVICES)
        results = await asyncio.gather(*(self.get_status(u) for u in ordered_units))
        return list(results)

    async def control_service(self, unit: str, action: str) -> dict[str, Any]:
        """Run an allowlisted action (`start`/`stop`/`restart`) and return updated status."""
        scope, cmd = build_action_command(unit, action)
        rc, _stdout, stderr = await self._runner(cmd)
        if rc != 0:
            detail = stderr or f"systemctl salió con código {rc}"
            raise ServiceCommandError(f"Error en {action} {unit}: {detail}")

        current = await self.get_status(unit)
        return {
            "unit": unit,
            "action": action,
            "scope": scope,
            "active": current["active"],
            "status": current["status"],
        }
