"""
FinSphere - Scripted Demo Reset
Recreates finsphere/data/finsphere.db from seed data and verifies 0 ledger mismatches.
Usage (PowerShell):
    python scripts/reset_demo.py
"""

import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from finsphere.database.db import get_backend_info, get_db_path, init_db  # noqa: E402
from finsphere.database.supabase_sync import is_supabase_rest_configured, sync_to_supabase  # noqa: E402
from finsphere.modules.reliability import reconcile  # noqa: E402


def main() -> None:
    init_db(force_recreate=True)
    report = reconcile()
    info = get_backend_info()
    print(f"Demo database reset on {info['label']} ({info['target']})")
    print(
        f"Reconciliation: {report['accounts_checked']} accounts checked, "
        f"{report['mismatch_count']} mismatches, healthy={report['healthy']}"
    )
    if is_supabase_rest_configured():
        sync_res = sync_to_supabase()
        print(f"Supabase HTTPS sync complete: {sum(sync_res['synced_rows'].values())} rows synced")
    if not report["healthy"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
