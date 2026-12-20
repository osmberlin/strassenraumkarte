#!/usr/bin/env python3
"""
Write meta.json: the data state of the published tiles.

The website (release file field `dataDateUrl`) reads it at runtime and shows
`dataDate` as "Datenstand" in the layer picker, so the date follows every tile
update without a new build of the website. upload.py --meta puts it next to
the tiles, after all tiles went up.

  {
    "dataDate": "2026-12-15",                 # date of the OSM data (UTC)
    "osmTimestamp": "2026-12-15T21:21:32Z",   # replication timestamp of the extract
    "updated": "2026-12-19T03:12:40+01:00",   # when the tiles were updated
    "tilesUpdated": 1234                      # tiles in this update
  }

Usage:
  update/make_meta.py --osm-timestamp 2026-12-15T21:21:32Z --tiles 1234 --out meta.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--osm-timestamp", required=True, help="ISO timestamp of the OSM data (e.g. osmium fileinfo replication timestamp)")
    p.add_argument("--tiles", type=int, default=0, help="Number of tiles in this update")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args(argv)

    if not re.match(r"^\d{4}-\d{2}-\d{2}T", args.osm_timestamp):
        print(f"Invalid --osm-timestamp: {args.osm_timestamp}", file=sys.stderr)
        return 1
    meta = {
        "dataDate": args.osm_timestamp[:10],
        "osmTimestamp": args.osm_timestamp,
        "updated": datetime.now().astimezone().isoformat(timespec="seconds"),
        "tilesUpdated": args.tiles,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(meta, indent=2) + "\n")
    print(json.dumps(meta))
    return 0


if __name__ == "__main__":
    sys.exit(main())
