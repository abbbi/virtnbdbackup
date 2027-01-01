#!/usr/bin/python3
"""
Copyright (C) 2023 Michael Ablassmeier <abi@grinser.de>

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
from argparse import Namespace
from typing import Dict, List
from libvirtnbdbackup import common as lib
from libvirtnbdbackup.output.target import OutputTarget
from libvirtnbdbackup.sparsestream import streamer
from libvirtnbdbackup.sparsestream.exceptions import StreamFormatException
from libvirtnbdbackup.exceptions import RestoreError
from libvirtnbdbackup.output.exceptions import OutputException


def get(
    diskFile: str, stream: streamer.SparseStream, inputSource: OutputTarget
) -> Dict[str, str]:
    """Read header from data file"""
    try:
        return lib.dumpMetaData(diskFile, stream, inputSource)
    except StreamFormatException as errmsg:
        raise RestoreError(
            f"Reading metadata from [{diskFile}] failed: [{errmsg}]"
        ) from errmsg
    except OutputException as errmsg:
        raise RestoreError(
            f"Reading data file [{diskFile}] failed: [{errmsg}]"
        ) from errmsg


def checkCompress(
    args: Namespace, stream: streamer.SparseStream, dataFiles: List[str]
) -> None:
    """The qcow2 compression driver used by --compress can not write to
    a cluster that is already allocated, thus applying an incremental or
    differential backup to the restored full backup fails. Refuse the
    restore if more than one of the data files to apply contains data."""
    if args.compress is not True:
        return

    withData: List[str] = []
    for dataFile in dataFiles:
        meta = get(dataFile, stream, args.inputSource)
        if int(meta["dataSize"]) > 0:
            withData.append(os.path.basename(dataFile))
        if args.until is not None and meta["checkpointName"] == args.until:
            break

    if len(withData) > 1:
        raise RestoreError(
            "Option --compress can only be used to restore a single full or copy"
            f" backup, restore would apply multiple data files: {withData}."
            " The qcow2 compression driver can't overwrite data written by a"
            " previous backup. Restore without --compress and compress the image"
            " afterwards using 'qemu-img convert -c', or use --until to restore"
            " the full backup only."
        )
