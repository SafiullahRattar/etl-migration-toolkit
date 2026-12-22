"""Command line entry point: etlmig assess | plan | baseline | reconcile."""

import argparse
import sys
from collections.abc import Sequence

from etlmig import __version__
from etlmig.errors import ToolkitError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="etlmig",
        description="Assess, sequence and reconcile a legacy PowerCenter ETL migration.",
    )
    parser.add_argument("--version", action="version", version=f"etlmig {__version__}")
    parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.run(args))
    except ToolkitError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
