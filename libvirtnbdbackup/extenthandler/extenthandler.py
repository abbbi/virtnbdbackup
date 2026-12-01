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

import logging
from typing import List, Any, Generator, Dict, Union
from nbd import CONTEXT_BASE_ALLOCATION
from libvirtnbdbackup.objects import Extent, _ExtentObj, Unix, TCP
from libvirtnbdbackup.common import humanize, safeInfo
from libvirtnbdbackup.exceptions import DiskBackupFailed

log = logging.getLogger("extenthandler")


# pylint: disable=too-many-instance-attributes
class ExtentHandler:
    """Query extent information about allocated and
    zeroed regions from the NBD server started by libvirt/qemu

    This implementation should return the same
    extent information as nbdinfo or qemu-img map
    """

    def __init__(
        self,
        nbdFh: Any,
        cType: Union[Unix, TCP],
        no_sparse_detection: bool,
    ) -> None:
        self.useQemu = False
        self._maxRequestBlock: int = 4294967295
        self._align: int = 512
        self._size: int = 0
        self._contextEnd: Dict[str, int] = {}

        if nbdFh.__class__.__name__ == "util":
            self.useQemu = True
        self._nbdFh = nbdFh
        self._cType = cType
        self._extentEntries: Dict = {}
        self.no_sparse_detection = no_sparse_detection

        if cType.metaContext == "":
            self._metaContext = CONTEXT_BASE_ALLOCATION
        else:
            self._metaContext = cType.metaContext

        if self.useQemu is False:
            contexts = self._nbdFh.nbd.get_nr_meta_contexts()
            log.debug("NBD server exports [%d] metacontexts:", contexts)
            for i in range(0, contexts):
                ctx = self._nbdFh.nbd.get_meta_context(i)
                if self.no_sparse_detection is True and ctx == CONTEXT_BASE_ALLOCATION:
                    continue
                self._extentEntries[ctx] = []
        else:
            if self.no_sparse_detection is False:
                self._extentEntries[CONTEXT_BASE_ALLOCATION] = []
            self._extentEntries[self._metaContext] = []

        log.debug("Primary meta context for backup: %s", self._metaContext)

    def _getExtentCallback(
        self, metacontext: str, offset: int, entries: List, status: str
    ) -> None:
        """Callback function called by libnbd for each extent
        that is returned

        The NBD server may return a different amount of extents for
        each meta context within one reply: qemu limits the number
        of extents per context (NBD_MAX_BLOCK_STATUS_EXTENTS), so a
        fragmented base:allocation map can end way before the dirty
        bitmap does. Track the processed offset per meta context and
        cut off parts of a reply that overlap with already received
        extents, as the next request starts at the lowest offset
        processed by any context.
        """
        log.debug("Metacontext is: %s", metacontext)
        log.debug("Offset is: %s", offset)
        log.debug("Status is: %s", status)
        if metacontext not in self._extentEntries:
            log.debug("Ignoring extents for meta context: %s", metacontext)
            return
        end = self._contextEnd[metacontext]
        pos = offset
        for length, flags in zip(entries[0::2], entries[1::2]):
            start = pos
            pos = min(pos + length, self._size)
            if pos <= end:
                continue
            self._extentEntries[metacontext] += [pos - max(start, end), flags]
            end = pos
        self._contextEnd[metacontext] = end
        log.debug("entries: %s", len(self._extentEntries[metacontext]))
        log.debug("Processed offsets for [%s]: %s", metacontext, end)

    def _setRequestAligment(self) -> int:
        """Align request size to nbd server"""
        align = self._nbdFh.nbd.get_block_size(0)
        if align == 0:
            align = self._align
        return self._maxRequestBlock - align + 1

    def queryExtents(self) -> List[Any]:
        """Query extents either via qemu or custom extent handler"""
        if self.useQemu:
            return self.queryExtentsQemu()

        return self.queryExtentsNbd()

    def queryExtentsQemu(self) -> List[Any]:
        """Use qemu utils to query extents from nbd server"""
        extents = []
        for ctx in iter(self._extentEntries):
            for extent in self._nbdFh.map(self._cType, ctx):
                extentObj = _ExtentObj(ctx, extent["length"], extent["type"])
                extents.append(extentObj)

        log.debug("Got %s extents from qemu command", len(extents))

        return extents

    def _extentsToObj(self) -> List[_ExtentObj]:
        """Go through extents and create a list of extent objects"""
        extentList = []
        for context, values in self._extentEntries.items():
            extentSizes = values[0::2]
            extentTypes = values[1::2]
            assert len(extentSizes) == len(extentTypes)
            ct = 0
            while ct < len(extentSizes):
                extentObj = _ExtentObj(context, extentSizes[ct], extentTypes[ct])
                extentList.append(extentObj)
                ct += 1

        return extentList

    @staticmethod
    def _unifyExtents(extentObjects: List[_ExtentObj]) -> Generator:
        """Unify extents. If a sequence of extents has the
        same type (data or zero) it is better to unify them
        into a bigger block, so during backup, less requests
        to the nbd server have to be sent
        """
        log.debug("Attempting to unify %s extents", len(extentObjects))
        cur = None
        for myExtent in extentObjects:
            if cur is None:
                cur = myExtent
            elif cur.type == myExtent.type and cur.context == myExtent.context:
                cur.length += myExtent.length
            else:
                yield cur
                cur = myExtent

        yield cur

    def queryExtentsNbd(self) -> List[_ExtentObj]:
        """Request used blocks/extents from the nbd service"""
        maxRequestLen = self._setRequestAligment()
        self._size = self._nbdFh.nbd.get_size()
        if not self._extentEntries:
            raise DiskBackupFailed("NBD server exports no usable meta context.")
        self._contextEnd = dict.fromkeys(self._extentEntries, 0)
        offset = 0
        while offset < self._size:
            request_length = min(self._size - offset, maxRequestLen)
            log.debug(
                "Block status request offset: %s length: %s", offset, request_length
            )
            self._nbdFh.nbd.block_status(
                request_length, offset, self._getExtentCallback
            )
            nextOffset = min(self._contextEnd.values())
            if nextOffset <= offset:
                raise DiskBackupFailed(
                    f"NBD server returned no extents at offset [{offset}] "
                    f"for meta contexts: {self._contextEnd}"
                )
            offset = nextOffset

        return self._extentsToObj()

    def setBlockType(self, context: str, blockType: int) -> bool:
        """Returns block type

        The extent types are as follows:

        For full backup:
            case 0  ("allocated")
            case 1: ("hole")
            case 2: ("zero")
            case 3: ("hole,zero")
        For checkpoint based inc/diff:
            case 0: ("clean")
            case 1: ("dirty")
        """
        data = None
        if context == CONTEXT_BASE_ALLOCATION:
            assert blockType in (0, 1, 2, 3)
            if blockType == 0:
                data = True
            if blockType == 1:
                data = False
            elif blockType == 2:
                data = True
            elif blockType == 3:
                data = False
        else:
            assert blockType in (0, 1)
            data = bool(blockType)

        assert data is not None
        return data

    def overlap(self, extents: List[Extent]) -> List[Extent]:
        """Find overlaps between base allocation and incremental bitmap to detect zero regions"""
        base_extents = [e for e in extents if e.context == CONTEXT_BASE_ALLOCATION]
        backup_extents = [
            e for e in extents if e.context == self._metaContext and e.data
        ]

        totalLength: int = 0
        result = []
        i = 0  # index for base_extents
        j = 0  # index for backup_extents
        while i < len(base_extents) and j < len(backup_extents):
            base = base_extents[i]
            backup = backup_extents[j]

            log.debug(
                "base: %d:%d(%s) bitmap: %d:%d(%s)",
                base.length,
                base.offset,
                str(base.data),
                backup.length,
                backup.offset,
                str(backup.data),
            )

            # Skip if either extent has data=False or no real intersection
            if not base.data or base.offset + base.length <= backup.offset:
                i += 1
                continue
            if not backup.data or backup.offset + backup.length <= base.offset:
                j += 1
                continue

            offset = max(base.offset, backup.offset)
            end = min(backup.offset + backup.length, base.offset + base.length)
            log.debug("-->: %d:%d", offset, end - offset)
            result.append(
                Extent(
                    context=base.context,
                    data=True,
                    offset=offset,
                    length=end - offset,
                )
            )
            totalLength += end - offset

            # advance
            if end == base.offset + base.length:
                i += 1
            if end == backup.offset + backup.length:
                j += 1

        if totalLength > 0:
            safeInfo(
                "Detected %d bytes [%s] non-sparse blocks for current bitmap.",
                totalLength,
                humanize(totalLength),
            )

        return result

    def _checkCoverage(self, extentList: List[Extent]) -> None:
        """Ensure the extents of each meta context cover the complete
        virtual disk: a gap would cause dirty data regions to be
        silently skipped during backup."""
        covered: Dict[str, int] = dict.fromkeys(self._extentEntries, 0)
        for extent in extentList:
            covered[extent.context] = covered.get(extent.context, 0) + extent.length
        # disk size is only known if extents are queried via libnbd,
        # if qemu tools are used all contexts must at least match.
        expected = self._size if self._size else max(covered.values(), default=0)
        if any(length != expected for length in covered.values()):
            raise DiskBackupFailed(
                f"Incomplete extent information from NBD server: covered bytes "
                f"per meta context: {covered}, expected: [{expected}]"
            )

    def queryBlockStatus(self) -> List[Extent]:
        """Check the status for each extent, whether if it is
        real data or zeroes, return a list of extent objects
        """
        safeInfo("Start receiving backup extents.")
        extents = self.queryExtents()
        safeInfo("Finished receiving extents.")
        extentList: List[Extent] = []
        start: int = 0
        baseStart: int = 0
        totalLength: int = 0
        for extent in self._unifyExtents(extents):
            extObj = Extent(
                extent.context,
                self.setBlockType(extent.context, extent.type),
                baseStart if extent.context == CONTEXT_BASE_ALLOCATION else start,
                extent.length,
            )
            extentList.append(extObj)
            if extent.context == CONTEXT_BASE_ALLOCATION:
                baseStart += extent.length
            else:
                start += extent.length
                if extObj.data:
                    totalLength += extent.length
            log.debug(
                "%s %d %d %d",
                extObj.context,
                extObj.data,
                extObj.offset,
                extObj.offset + extObj.length,
            )
        self._checkCoverage(extentList)
        if self.no_sparse_detection is True:
            safeInfo("Skipping detection of sparse/fstrimmed blocks.")
            return extentList

        if self._metaContext != CONTEXT_BASE_ALLOCATION:
            log.debug("Detected [%d] bytes of changed data regions.", totalLength)
            extentList = self.overlap(extentList)
        return extentList
