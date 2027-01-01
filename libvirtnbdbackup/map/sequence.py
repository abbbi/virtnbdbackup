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


def findBase(
    inputSource: OutputTarget, backupDir: str, disk: Optional[str] = None
) -> str:
    """Find the full or copy backup in a backup directory. If the
    directory contains backups of multiple disks, the disk to map
    must be specified."""
    pattern = "*.data" if disk is None else f"{disk}.*.data"
    baseFiles = [
        f
        for f in inputSource.list(backupDir, pattern)
        if f.endswith((".full.data", ".copy.data"))
    ]
    if not baseFiles:
        raise RestoreError(f"No full or copy backup found: [{backupDir}/{pattern}]")
    if len(baseFiles) > 1:
        disks = ", ".join(os.path.basename(f).split(".")[0] for f in baseFiles)
        raise RestoreError(
            f"Backup directory contains multiple disks: [{disks}],"
            " select disk using --disk"
        )
    return baseFiles[0]


def _matches(dataFile: str, until: str) -> bool:
    """Check if data file is the one specified via --until: either
    by its file name or, for incremental backups, by its checkpoint
    name. The checkpoint name from the stream header is not used:
    differential backups store the name of the next checkpoint."""
    name = os.path.basename(dataFile)
    if until.endswith(".data"):
        return name == os.path.basename(until)
    return name.endswith(f".inc.{until}.data")


def cut(dataFiles: List[str], until: Optional[str]) -> List[str]:
    """Return sequence of data files up to and including the
    file specified via --until"""
    if until is None:
        return dataFiles
    for idx, dataFile in enumerate(dataFiles):
        if _matches(dataFile, until):
            logging.info("Stopping sequence at [%s]", dataFile)
            return dataFiles[: idx + 1]
    raise RestoreError(f"Unable to find [{until}] in backup sequence")


def detect(
    stream: streamer.SparseStream,
    inputSource: OutputTarget,
    fullFile: str,
    until: Optional[str] = None,
) -> List[str]:
    """Build the sequence of data files for the disk of the
    given full or copy backup: the base file followed by all
    incremental and differential backups found next to it,
    ordered by the backup date stored in their header, up to
    the file specified via until.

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
    backupDates = {}
    for dataFile in inputSource.list(targetDir, f"{disk}.*.data"):
        level = os.path.basename(dataFile)[len(disk) + 1 :].split(".")[0]
        if level not in ("inc", "diff"):
            continue
        meta = header.get(dataFile, stream, inputSource)
        backupDates[dataFile] = meta.get("date", "")

    # list() returns the files ordered by modification time, sorting
    # is stable: backups with the same date keep that order.
    backups = sorted(backupDates, key=lambda dataFile: backupDates[dataFile])

    # Apply --until before superseded differential backups are
    # skipped, so it can also stop at a differential backup.
    backups = cut([fullFile] + backups, until)

    sequence: List[str] = []
    skipped: List[str] = []
    pendingDiff: Optional[str] = None
    for dataFile in backups:
        if ".diff." in os.path.basename(dataFile):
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
        len(sequence) - 1,
        disk,
    )
    for dataFile in skipped:
        logging.info("Skipping superseded differential backup: [%s]", dataFile)
    return sequence
