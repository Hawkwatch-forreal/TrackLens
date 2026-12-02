import argparse
import sqlite3
import sys
from pathlib import Path

from playwright.sync_api import Error

from .audit import audit_page
from .access import is_loopback
from .model import ConsentStatus, Scenario
from .storage import DATASETS, DEFAULT_DB, read_dataset, save_audit


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tracklens", description="Audit tracking and consent.")
    commands = parser.add_subparsers(dest="command", required=True)
    audit = commands.add_parser("audit", help="Run the three scenarios on a loopback fixture.")
    audit.add_argument("url")
    audit.add_argument("--db", type=Path, default=DEFAULT_DB)
    audit.add_argument("--observation-ms", type=int, default=2_500)
    audit.add_argument("--consent-timeout-ms", type=int, default=3_000)
    audit.add_argument("--navigation-timeout-ms", type=int, default=20_000)
    export = commands.add_parser("export", help="Export one dataset as UTF-8 CSV.")
    export.add_argument("dataset", choices=DATASETS)
    export.add_argument("output", type=Path)
    export.add_argument("--db", type=Path, default=DEFAULT_DB)
    export.add_argument("--audit-id", type=int)
    args = parser.parse_args(argv)

    try:
        if args.command == "export":
            frame = read_dataset(args.db, args.dataset, args.audit_id)
            with args.output.open("x", encoding="utf-8-sig", newline="") as output:
                frame.to_csv(output, index=False)
            print(f"Exported {len(frame)} rows to {args.output}")
            return 0

        if not is_loopback(args.url):
            raise ValueError("Use the reviewed research queue for live sites.")
        result = audit_page(
            args.url, observation_ms=args.observation_ms,
            consent_timeout_ms=args.consent_timeout_ms,
            navigation_timeout_ms=args.navigation_timeout_ms,
        )
        audit_id = save_audit(args.db, result)
    except Error as error:
        first_line = str(error).splitlines()[0] or type(error).__name__
        print(f"Playwright startup failed. {first_line}", file=sys.stderr)
        return 1
    except (ValueError, sqlite3.Error, OSError) as error:
        print(f"TrackLens could not complete the command. {error}", file=sys.stderr)
        return 1

    print(f"Saved audit {audit_id} for {result.target_origin}")
    incomplete = False
    for row in result.scenarios:
        status = row.error or row.consent_status.value
        print(f"{row.scenario.value}: {status}, {row.requests.total()} recognized requests")
        incomplete |= bool(row.error) or (
            row.scenario != Scenario.NO_INTERACTION and row.consent_status != ConsentStatus.CLICKED
        )
    return 2 if incomplete else 0


if __name__ == "__main__":
    raise SystemExit(main())
