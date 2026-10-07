"""Read-only Linux host counters; no process names or per-user information."""

from pathlib import Path
from fastapi import APIRouter, Depends
from .auth import current_user

router = APIRouter(prefix="/api")


@router.get("/system")
def system_status(user=Depends(current_user)):
    try:
        # /proc reports host totals in Docker, not this API container's limits.
        cpu = [int(n) for n in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
        memory = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            name, value = line.split(":", 1)
            memory[name] = int(value.split()[0]) * 1024
        return {
            "scope": "host",
            "cpu_total": sum(cpu),
            "cpu_busy": sum(cpu) - cpu[3] - cpu[4],
            "memory_total": memory["MemTotal"],
            "memory_used": memory["MemTotal"] - memory["MemAvailable"],
        }
    except (OSError, ValueError, KeyError, IndexError):
        return {"scope": "host", "unavailable": True}
