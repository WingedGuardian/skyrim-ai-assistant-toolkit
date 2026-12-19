#!/usr/bin/env python3
"""Export the toolkit's read-only active plugin order for skyrim-winner."""
import argparse
import json
from pathlib import Path
import sys

from housecarl_integration.order import read_order


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("edition", choices=("SE", "VR"))
    parser.add_argument("game", type=Path)
    parser.add_argument("plugins", type=Path)
    parser.add_argument("--mo2-mods", type=Path)
    parser.add_argument("--mo2-overwrite", type=Path)
    args = parser.parse_args()
    try:
        slots, *_ = read_order({
            "edition": args.edition, "data_dir": str(args.game / "Data"),
            "plugins_txt": str(args.plugins),
            "asset_provider": "mo2-vfs" if args.mo2_mods else "deployed-data",
            "mods_dir": args.mo2_mods, "overwrite_dir": args.mo2_overwrite,
        })
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(slots))
    return 0


if __name__ == "__main__":
    sys.exit(main())
