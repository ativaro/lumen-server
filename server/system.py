"""Read-only Linux host counters for the agent tool; no process names or per-user information.

The HTTP route is served natively (rust/src/backups_admin/admin.rs). This function only remains
for the Python `lumen_system_status` tool until that tool moves to the native tool host.
"""

from pathlib import Path


def system_status(user):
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
