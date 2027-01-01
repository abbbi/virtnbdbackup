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

from typing import List, Any, Tuple, IO, Union
from tqdm import tqdm
from nbd import Error as nbdError
from libvirtnbdbackup import block
from libvirtnbdbackup import lz4
from libvirtnbdbackup.exceptions import DiskBackupFailed
from libvirtnbdbackup.objects import Extent
from libvirtnbdbackup.nbdcli.client import client as nbdClient

# pylint: disable=too-many-arguments,too-many-positional-arguments


def write(
    writer: IO[Any],
    blk: Extent,
    nbdCon: nbdClient,
    btype: str,
    compress: Union[bool, int],
    pbar: tqdm,
    chunkSize: int,
) -> Tuple[int, List[int]]:
    """During extent processing, consecutive blocks with
    the same type(data or zeroed) are unified into one big chunk.
    This helps to reduce requests to the NBD Server.

    But in cases where the block to be saved exceeds the maximum
    recommended request size (nbdClient.maxRequestSize), we
    need to split one big request into multiple not exceeding
    the limit

    If compression is enabled, the data of each request is compressed
    in lz4 frames of at most chunkSize bytes of original data. The
    function returns a list of sizes for the compressed frames, which
    is appended to the end of the stream.
    """
    wSize = 0
    cSizes = []
    for blocklen, blockOffset in block.step(
        blk.offset, blk.length, nbdCon.maxRequestSize
    ):
        if btype == "raw":
            writer.seek(blockOffset)

        try:
            data = nbdCon.nbd.pread(blocklen, blockOffset)
        except nbdError as e:
            raise DiskBackupFailed(e) from e

        if compress is not False:
            view = memoryview(data)
            for pos in range(0, len(view), chunkSize):
                compressed = lz4.compressFrame(view[pos : pos + chunkSize], compress)
                wSize += writer.write(compressed)
                cSizes.append(len(compressed))
        else:
            wSize += writer.write(data)

        pbar.update(blocklen)

    return wSize, cSizes


def read(
    reader: IO[Any],
    offset: int,
    length: int,
    nbdCon: nbdClient,
    pbar: tqdm,
) -> int:
    """Read uncompressed data from reader and write to nbd connection,
    split into requests not exceeding the maximum request size of the
    NBD server.
    """
    wSize = 0
    for blocklen, blockOffset in block.step(offset, length, nbdCon.maxRequestSize):
        data = reader.read(blocklen)
        nbdCon.nbd.pwrite(data, blockOffset)
        wSize += len(data)
        pbar.update(blocklen)

    return wSize


def readCompressed(
    reader: IO[Any],
    offset: int,
    frames: List[int],
    nbdCon: nbdClient,
    pbar: tqdm,
) -> int:
    """Read lz4 frames from reader and write the decompressed data to
    the nbd connection.

    Frames are read from the stream using the compressed sizes stored
    in the compression trailer, so the chunk size used during backup
    does not matter.

    The decompressed data is collected and written back to the original
    offset in the virtual machine disk image in requests of the maximum
    request size of the NBD server, only the last request of a block is
    smaller. This way the size of the write requests does not depend on
    the size of the frames: the qcow2 compression driver used by
    virtnbdrestore --compress fails if multiple requests write to the
    same cluster.
    """
    wSize = 0
    pending = bytearray()
    for count, frameSize in enumerate(frames, start=1):
        pending += lz4.decompressFrame(reader.read(frameSize))
        lastFrame = count == len(frames)
        while len(pending) >= nbdCon.maxRequestSize or (lastFrame and pending):
            size = min(len(pending), nbdCon.maxRequestSize)
            # the view must be released before the bytearray is resized
            with memoryview(pending)[:size] as data:
                nbdCon.nbd.pwrite(data, offset + wSize)
            del pending[:size]
            wSize += size
            pbar.update(size)

    return wSize
