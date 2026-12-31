#!/usr/bin/python3
"""
Copyright (C) 2026  Michael Ablassmeier <abi@grinser.de>

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""
import os
import logging
from typing import List, Optional
from libvirtnbdbackup.output.target import OutputTarget
from libvirtnbdbackup.restore import header
from libvirtnbdbackup.sparsestream import streamer
from libvirtnbdbackup.exceptions import RestoreError


def detect(
    stream: streamer.SparseStream, inputSource: OutputTarget, fullFile: str
) -> List[str]:
    """Build the sequence of data files for the disk of the
    given full or copy backup: the base file followed by all
    incremental and differential backups found next to it,
    ordered by the backup date stored in their header.

    A differential backup contains all changes since the last
    checkpoint and does not create one itself: the next incremental
    or a newer differential backup contains all of its blocks. Thus
    only the latest differential backup taken after the last
    incremental backup is part of the sequence."""
    meta = header.get(fullFile, stream, inputSource)
    if meta["incremental"]:
        raise RestoreError(
            f"Automatic sequence detection requires a full or copy backup: [{fullFile}]"
        )

    targetDir = os.path.dirname(os.path.abspath(fullFile))
    disk = meta["diskName"]
    candidates = []
    # list() returns files sorted by modification time, which the
    # stable sort below keeps for backups with the same date
    for dataFile in inputSource.list(targetDir, f"{disk}.*.data"):
        level = os.path.basename(dataFile)[len(disk) + 1 :].split(".")[0]
        if level not in ("inc", "diff"):
            continue
        date = header.get(dataFile, stream, inputSource).get("date", "")
        candidates.append((date, level, dataFile))
    candidates.sort(key=lambda c: c[0])

    sequence: List[str] = []
    skipped: List[str] = []
    pendingDiff: Optional[str] = None
    for _, level, dataFile in candidates:
        if level == "diff":
            if pendingDiff is not None:
                skipped.append(pendingDiff)
            pendingDiff = dataFile
            continue
        if pendingDiff is not None:
            skipped.append(pendingDiff)
            pendingDiff = None
        sequence.append(dataFile)
    if pendingDiff is not None:
        sequence.append(pendingDiff)

    logging.info(
        "Detected [%s] incremental or differential backups for disk [%s]",
        len(sequence),
        disk,
    )
    for dataFile in skipped:
        logging.info("Skipping superseded differential backup: [%s]", dataFile)
    return [fullFile] + sequence
