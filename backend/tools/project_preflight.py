"""Read-only deployment checks for TNUT AI Assistant backend.

Run from backend: python -m tools.project_preflight
No credentials are printed; does not touch PostgreSQL or websites.
"""
from __future__ import annotations

from pathlib import Path

BASE = Path(__file__).resolve().parents[1]


def main() -> int:
    requirements = [
        ("Backend config", BASE / ".env"),
        ("Python environment", BASE / ".venv" / "Scripts" / "python.exe"),
        ("Processing worker CMD", BASE / "run_portal_worker.cmd"),
        ("Portal Sync CMD", BASE / "run_portal_sync.cmd"),
        ("Web audit + inbox CMD", BASE / "run_tnut_web_audit_review.cmd"),
        ("Approved ingestion CMD", BASE / "run_tnut_web_approved_ingest.cmd"),
        ("Local Review Inbox", BASE / "logs" / "web_audit_ops" / "review_inbox.sqlite3"),
        ("Audit rotation cursor", BASE / "logs" / "web_audit_ops" / "rotation_state.json"),
    ]
    print("TNUT BACKEND PREFLIGHT (read only)")
    for label, target in requirements:
        print(f"{'OK ' if target.exists() else 'MISS'} {label}: {target.relative_to(BASE)}")
    worker = (BASE / "run_portal_worker.cmd").read_text(encoding="utf-8")
    web = (BASE / "run_tnut_web_audit_review.cmd").read_text(encoding="utf-8")
    print("OK  Portal worker stale auto-recovery disabled" if "--recover-stale" not in worker
          else "WARN Portal worker still enables stale recovery; review before scheduling")
    print("OK  Web audit includes Review Inbox" if "tnut_web_review_ops" in web
          else "WARN Web audit task may not populate Review Inbox")
    if not (BASE / ".env").exists() or not (BASE / ".venv" / "Scripts" / "python.exe").exists():
        print("NOTE: These are expected to be missing from the SOURCE ZIP; preserve existing runtime files.")
    print("NO FILES OR DATABASES MODIFIED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
