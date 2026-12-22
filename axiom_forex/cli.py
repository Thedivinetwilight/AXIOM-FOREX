"""Small local command-line entry point for the LIVE workstation.

The CLI starts or inspects the attach-only workstation only. It has no direct
order command, local-fill command, credential flow, account-switch action,
runner, or automatic execution start.
"""

from __future__ import annotations

import argparse
import sys
from typing import Sequence


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="axiom-forex", description="AXIOM attach-only LIVE workstation")
    sub = parser.add_subparsers(dest="command", required=True)
    clock = sub.add_parser(
        "check-clock",
        help="show whether live MT5 clock evidence is currently supportable (read-only)",
    )
    clock.add_argument(
        "--explain",
        action="store_true",
        help="print the safety limitation without loading or connecting to MT5",
    )
    workstation = sub.add_parser("workstation", help="start the local attach-only LIVE workstation")
    workstation.add_argument(
        "workstation_args",
        nargs=argparse.REMAINDER,
        help="arguments passed to the workstation launcher",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    values = list(argv) if argv is not None else list(sys.argv[1:])
    # The workstation owns its flags. Dispatch its remainder before the outer
    # parser gets a chance to reject a legitimate launch flag; this supports the
    # conventional ``workstation -- --no-browser`` spelling and the shorter
    # ``workstation --no-browser`` spelling equally.
    if values and values[0] == "check-clock":
        # This diagnostic intentionally does not attach to a terminal. It
        # reports the supported timestamp model and makes clear that no actual
        # broker compatibility check has been performed.
        parser = build_parser()
        parser.parse_args(values)
        print(
            "NOT CHECKED: no terminal was attached. Live quote freshness uses "
            "MetaQuotes-documented UTC copy_ticks_from data; daily loss uses "
            "durable AXIOM UTC order records matched to exact broker deal IDs. "
            "Unmatched or ambiguous fills block entries. Run the read-only "
            "workstation check on the target broker before enabling LIVE; "
            "Tradeify compatibility is unverified."
        )
        return 2
    if values and values[0] == "workstation":
        from .workstation.launch import main as launch

        forwarded = values[1:]
        if forwarded[:1] == ["--"]:
            forwarded = forwarded[1:]
        return int(launch(forwarded))
    args = build_parser().parse_args(values)
    if args.command != "workstation":  # defensive for future parser changes
        return 2
    from .workstation.launch import main as launch

    return int(launch([]))


if __name__ == "__main__":
    raise SystemExit(main())
