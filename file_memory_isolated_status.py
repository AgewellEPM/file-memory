"""Bounded, local memory status for the IsolatedTester Quick Action.

The meter measures abandoned gateways and their owned backends. Active client
memory is reported separately and never triggers an automatic reset.
"""

import ctypes
import errno
import json
import os
from pathlib import Path

from file_memory_isolated_reset import _inventory, _role, _snapshot

RESET_LIMIT_BYTES = 1024 ** 3


class RusageInfoV0(ctypes.Structure):
    # macOS SDK sys/resource.h: RUSAGE_INFO_V0. Physical footprint includes
    # compressed/paged memory, unlike an RSS-only process list.
    _fields_ = [("ri_uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64) for name in (
            "ri_user_time", "ri_system_time", "ri_pkg_idle_wkups",
            "ri_interrupt_wkups", "ri_pageins", "ri_wired_size",
            "ri_resident_size", "ri_phys_footprint", "ri_proc_start_abstime",
            "ri_proc_exit_abstime",
        )
    ]


def _physical_footprint(pid: int) -> int:
    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    function = library.proc_pid_rusage
    function.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    function.restype = ctypes.c_int
    info = RusageInfoV0()
    if function(pid, 0, ctypes.byref(info)) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    return int(info.ri_phys_footprint)


def isolated_tester_status() -> dict:
    home, uid = Path.home(), os.getuid()
    before = _snapshot()
    gateways, roots, abandoned = _inventory(before, home, uid)
    gateway_ids = {p.pid for p in gateways}
    managed = [p for p in before.values() if p.uid == uid and (
        p.pid in gateway_ids
        or (p.parent in gateway_ids and _role(p, home) in {"native", "vision"})
    )]
    total, reclaimable, errors = 0, 0, []
    for process in managed:
        try:
            size = _physical_footprint(process.pid)
        except OSError as exc:
            if exc.errno != errno.ESRCH:
                errors.append("PID %s: %s" % (process.pid, exc))
            continue
        total += size
        if process.pid in abandoned:
            reclaimable += size
    return {
        "ok": not errors, "measurement": "physical_footprint",
        "total_memory_bytes": total, "abandoned_memory_bytes": reclaimable,
        "reset_limit_bytes": RESET_LIMIT_BYTES,
        "fill_fraction": min(1.0, reclaimable / RESET_LIMIT_BYTES),
        "abandoned_connections": len(roots), "abandoned_processes": len(abandoned),
        "active_connections": len(gateways) - len(roots),
        "reset_recommended": not errors and bool(roots) and reclaimable >= RESET_LIMIT_BYTES,
        "errors": errors,
    }


def cmd_isolated_tester_status(args) -> None:
    print(json.dumps(isolated_tester_status()))
