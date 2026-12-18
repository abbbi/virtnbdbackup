#!/usr/bin/python3
"""
Copyright (C) 2023  Michael Ablassmeier <abi@grinser.de>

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
import json
from itertools import groupby
from typing import List, Dict, Tuple, IO, Any, Optional
from argparse import Namespace
from libvirtnbdbackup import common as lib
from libvirtnbdbackup import lz4
from libvirtnbdbackup.exceptions import RestoreError
from libvirtnbdbackup.sparsestream import streamer
from libvirtnbdbackup.sparsestream import types
from libvirtnbdbackup.sparsestream.exceptions import StreamFormatException


def _frameSize(reader: IO[Any], offset: int, csize: int) -> int:
    """Return uncompressed size of the lz4 frame at offset, uses the
    content size from the frame header if present, otherwise the frame
    is decompressed."""
    pos = reader.tell()
    reader.seek(offset)
    header = reader.read(min(csize, 32))
    size = lz4.frameContentSize(header)
    if not size:
        reader.seek(offset)
        size = len(lz4.decompressFrame(reader.read(csize)))
    reader.seek(pos)
    return size


def _compressedFrames(
    reader: IO[Any], start: int, length: int, csizes: Any
) -> List[Dict[str, Any]]:
    """Split a compressed data block into its lz4 frames. The trailer
    entry is either the compressed size of a single frame (int) or a dict
    {totalsize: [framesizes]} for blocks written in multiple chunks."""
    if isinstance(csizes, dict):
        frames = list(csizes.values())[0]
    else:
        frames = [csizes]

    result = []
    fileOffset = reader.tell()
    originalOffset = start
    for csize in frames:
        size = _frameSize(reader, fileOffset, csize)
        result.append(
            {
                "offset": fileOffset,
                "originalOffset": originalOffset,
                "length": size,
                "compressedLength": csize,
                "frameOffset": 0,
            }
        )
        fileOffset += csize
        originalOffset += size

    if originalOffset != start + length:
        raise RestoreError(
            f"Compressed frames at [{start}] decompress to "
            f"[{originalOffset - start}] bytes, expected [{length}]"
        )
    return result


def _parse(
    stream: streamer.SparseStream, sTypes: types.SparseStreamTypes, reader: IO[Any]
) -> Tuple[List, Dict]:
    """Read block offsets from backup stream image"""
    try:
        kind, start, length = stream.readFrame(reader)
        meta = stream.loadMetadata(reader.read(length))
    except StreamFormatException as errmsg:
        logging.error("Unable to read metadata header: %s", errmsg)
        raise RestoreError from errmsg

    trailer = None
    if lib.isCompressed(meta):
        trailer = stream.readCompressionTrailer(reader)
        logging.info("Found compression trailer in [%s]", reader.name)

    assert reader.read(len(sTypes.TERM)) == sTypes.TERM

    dataRanges: List = []
    count: int = 0
    dataBlockCnt: int = 0
    while True:
        kind, start, length = stream.readFrame(reader)
        if kind == sTypes.STOP:
            break

        base: Dict[str, Any] = {
            "data": kind == sTypes.DATA,
            "file": os.path.abspath(reader.name),
            "inc": meta["incremental"],
            "compressed": False,
        }

        if kind == sTypes.DATA and trailer is not None:
            frames = _compressedFrames(reader, start, length, trailer[dataBlockCnt])
            for frame in frames:
                dataRanges.append({**base, **frame, "count": count, "compressed": True})
                count += 1
            reader.seek(sum(f["compressedLength"] for f in frames), os.SEEK_CUR)
            assert reader.read(len(sTypes.TERM)) == sTypes.TERM
            dataBlockCnt += 1
            continue

        dataRanges.append(
            {
                **base,
                "count": count,
                "offset": reader.tell(),
                "originalOffset": start,
                "length": length,
            }
        )
        count += 1

        if kind == sTypes.DATA:
            reader.seek(length, os.SEEK_CUR)
            assert reader.read(len(sTypes.TERM)) == sTypes.TERM

    return dataRanges, meta


def get(
    args: Namespace,
    stream: streamer.SparseStream,
    sTypes: types.SparseStreamTypes,
    dataFiles: List,
) -> List:
    """Get data ranges for each file specified"""
    dataRanges = []
    for dFile in dataFiles:
        try:
            # only the frame headers are read, the data in between is
            # skipped: a buffered reader would fetch a complete buffer
            # from the file for each header
            # pylint: disable=consider-using-with
            reader = open(dFile, "rb", buffering=0)
        except OSError as e:
            logging.error("[%s]: [%s]", dFile, e)
            raise RestoreError from e

        Range, meta = _parse(stream, sTypes, reader)
        if Range is False or meta is False:
            logging.error("Unable to read meta header from backup file.")
            raise RestoreError("Invalid header")
        dataRanges.extend(Range)

        if args.verbose is True:
            logging.info(json.dumps(dataRanges, indent=4))
        else:
            logging.info(
                "Parsed [%s] block offsets from file [%s]", len(dataRanges), dFile
            )
        reader.close()

    return dataRanges


def _cut(block: Dict[str, Any], start: int, end: int) -> Dict[str, Any]:
    """Return the part of a block between the disk offsets start and
    end. Data blocks point to the matching position in the backup file,
    compressed blocks to the position within the decompressed lz4 frame."""
    skip = start - block["originalOffset"]
    part = {**block, "originalOffset": start, "length": end - start}
    if block["compressed"]:
        part["frameOffset"] = block["frameOffset"] + skip
    elif block["data"]:
        part["offset"] = block["offset"] + skip
    return part


def _overlay(base: List, blocks: List) -> List:
    """Replace the ranges in base which are covered by the blocks of a
    more recent backup. Both lists must be sorted by disk offset."""
    result: List = []
    pending = iter(base)
    old: Optional[Dict[str, Any]] = next(pending, None)
    for new in blocks:
        start = new["originalOffset"]
        end = start + new["length"]
        while old is not None and old["originalOffset"] < end:
            oldStart = old["originalOffset"]
            oldEnd = oldStart + old["length"]
            if oldStart < start:
                result.append(_cut(old, oldStart, min(oldEnd, start)))
            if oldEnd > end:
                old = _cut(old, end, oldEnd)
                break
            old = next(pending, None)
        result.append(new)

    if old is not None:
        result.append(old)
    result.extend(pending)
    return result


def merge(dataRanges: List) -> List:
    """Merge the blocks of all backup files into one block map for the
    virtual disk. Blocks from an incremental or differential backup
    replace the ranges they cover in the files before them, so each
    offset points to the most recent backup which contains it."""
    merged: List = []
    for _, blocks in groupby(dataRanges, key=lambda x: x["file"]):
        merged = _overlay(merged, list(blocks))
    return merged


def dump(tfile: IO, dataRanges: List) -> bool:
    """Dump block map to temporary file"""
    try:
        tfile.write(json.dumps(dataRanges, indent=4).encode())
        return True
    except OSError as e:
        logging.error("Unable to write blockmap file: %s", e)
        return False
