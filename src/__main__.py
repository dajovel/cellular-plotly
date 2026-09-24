"""Usage: python3 -m src INPUT [-o OUTPUT]."""

import argparse
import json
from pathlib import Path
import sys

from .parser import parse_log


def main():
    parser = argparse.ArgumentParser(description="Parse recorded ofono AT logs into command-grouped JSON.")
    parser.add_argument("input", type=Path)
    parser.add_argument("-o", "--output", type=Path, help="Write JSON here (default: stdout)")
    args = parser.parse_args()
    if args.output and args.input.resolve() == args.output.resolve():
        parser.error("input and output must be different files")
    try:
        with args.input.open(encoding="utf-8", newline="") as stream:
            parsed = parse_log(stream.read(), source=str(args.input))
        output = json.dumps(parsed, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        if args.output:
            args.output.write_text(output, encoding="utf-8")
        else:
            sys.stdout.write(output)
    except (OSError, UnicodeError) as exc:
        parser.exit(1, f"error: {exc}\n")


if __name__ == "__main__":
    main()
