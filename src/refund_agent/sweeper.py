"""Find runs whose worker died, and finish them.

A run is dead when it is still 'running' but its lease has expired: nobody is
renewing it. Nothing here knows which cases exist; it asks the database.
"""

from __future__ import annotations

from .runner import parse_case_id, run_local
from .store import expired_runs, record_event


def sweep() -> int:
    """Resume every dead run. Returns how many were taken over."""
    resumed = 0

    for run_id, case_id in expired_runs():
        ticket_id, order_id = parse_case_id(case_id)
        print(f"run {run_id} ({case_id}) lease expired; taking over")
        record_event(run_id, "run.taken_over", {"case_id": case_id})
        run_local(ticket_id, order_id)
        resumed += 1

    if resumed == 0:
        print("nothing to recover")
    return resumed
