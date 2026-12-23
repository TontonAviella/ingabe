#!/usr/bin/env python3
"""Pack the stored drone maps again by hand, all of them; every night the new ones are (src/services/map_repacking.py).

    python scripts/repack_maps.py            # packs and compares each map beside the stored one; no map changes
    python scripts/repack_maps.py --switch   # puts the packed maps in place of the stored ones

The first takes hours (6 to 7 minutes per stored GB with four cores) and can be stopped and started again. The second takes
minutes.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.services import map_repacking  # noqa: E402
from src.utils import get_async_s3_client, get_bucket_name  # noqa: E402


def _say(line: str) -> None:
    print(line, flush=True)


async def main(switching: bool) -> int:
    s3, bucket, done = await get_async_s3_client(), get_bucket_name(), map_repacking.Packing()
    await (map_repacking.switch if switching else map_repacking.pack)(s3, bucket, done, _say)
    return 1 if done.failed else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--switch", action="store_true", help="put the packed maps in place of the stored ones")
    raise SystemExit(asyncio.run(main(parser.parse_args().switch)))
