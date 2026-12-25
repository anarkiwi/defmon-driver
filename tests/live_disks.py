"""Fetch the defMON release disks the live scripts run against.

The disks are not distributed with this package. They come, checksummed, from the
release archive on the defMON wiki. Usage: python -m tests.live_disks DIR
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from fixturecache import Cache, Entry

ARCHIVE = "https://defmon.vandervecken.com/lib/exe/fetch.php?media=download:defmon-20201008.zip"
ARCHIVE_SHA = "6ec5bcd5d80cdd171fe4a83ccc4b3e010eed1a51ac48eb041c3b85dfc44d0b12"
DISKS = {
    "defmon-20201008.d64": "b938847880a009c688d6d9b3f9b8fbea6ce93723772f31cf8c5b9a41b4db06e3",
    "defmon-withtunes.d64": "e23885ebcfb17e398a32d75120c6091f5c755c84bff6658df1b4e4ad6156e516",
}


def fetch(directory: Path) -> list[Path]:
    """Both release disks, verified, in ``directory``."""
    directory.mkdir(parents=True, exist_ok=True)
    cache = Cache()
    paths = []
    for name, sha in DISKS.items():
        entry = Entry(sha, archive=ARCHIVE, archive_sha256=ARCHIVE_SHA, member=name)
        paths.append(directory / name)
        shutil.copyfile(cache.resolve(entry), paths[-1])
    return paths


if __name__ == "__main__":
    for disk in fetch(Path(sys.argv[1])):
        print(disk)
