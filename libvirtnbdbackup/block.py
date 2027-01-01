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

from typing import Generator, IO, Any, Union
from nbd import Error as nbdError
from libvirtnbdbackup import lz4
from libvirtnbdbackup.exceptions import BackupException
from libvirtnbdbackup.objects import Extent
from libvirtnbdbackup.nbdcli.client import client as nbdClient


def step(offset: int, length: int, maxRequestSize: int) -> Generator:
    """Split block into parts not exceeding the maximum request size."""
    blockOffset = offset
    while blockOffset < offset + length:
        blocklen = min(offset + length - blockOffset, maxRequestSize)
        yield blocklen, blockOffset
        blockOffset += blocklen


def write(
    writer: IO[Any],
    block: Extent,
    nbdCon: nbdClient,
    btype: str,
    compress: Union[bool, int],
) -> int:
    """Write single block that does not exceed nbd maxRequestSize
    setting. In case compression is enabled, single blocks are
    compressed using lz4.
    """
    if btype == "raw":
        writer.seek(block.offset)

    try:
        data = nbdCon.nbd.pread(block.length, block.offset)
    except nbdError as e:
        raise BackupException(e) from e

    if compress is not False:
        data = lz4.compressFrame(data, compress)

    return writer.write(data)
