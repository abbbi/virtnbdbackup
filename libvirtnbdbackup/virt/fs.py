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
from typing import Any, Dict, List, Optional
import libvirt

log = logging.getLogger("fs")


def _filesystems(guestInfo: Dict[str, Any]) -> Optional[List[str]]:
    """Get list of filesystems from the guest information collected
    via qemu guest agent before the backup has been started"""
    if "fs.count" not in guestInfo:
        return None

    filesystems = []
    for i in range(0, guestInfo["fs.count"]):
        mountpoint = guestInfo.get(f"fs.{i}.mountpoint", "?")
        fstype = guestInfo.get(f"fs.{i}.fstype", "?")
        filesystems.append(f"{mountpoint} ({fstype})")
    return filesystems


def _check(frozen: int, filesystems: Optional[List[str]]) -> None:
    """Warn if not all filesystems have been frozen. The guest agent
    only reports the amount of frozen filesystems, not which ones:
    filesystems not supporting freeze (such as vfat) are skipped."""
    if filesystems is None or frozen == len(filesystems):
        return
    log.warning(
        "Freezed [%s] of [%s] filesystems, data on filesystems "
        "not frozen may be inconsistent.",
        frozen,
        len(filesystems),
    )
    log.warning("Filesystems expected to be frozen: [%s]", ", ".join(filesystems))


def freeze(
    domObj: libvirt.virDomain, mountpoints: Optional[str], guestInfo: Dict[str, Any]
) -> bool:
    """Attempt to freeze domain filesystems using qemu guest agent"""
    state, _ = domObj.state()
    if state == libvirt.VIR_DOMAIN_PAUSED:
        log.info("Skip freezing filesystems: domain is in paused state")
        return False

    log.debug("Attempting to freeze filesystems.")
    try:
        if mountpoints is not None:
            mountpointList = mountpoints.split(",")
            frozen = domObj.fsFreeze(mountpointList)
            log.info("Freezed [%s] filesystems.", frozen)
            _check(frozen, mountpointList)
        else:
            frozen = domObj.fsFreeze()
            log.info("Freezed [%s] filesystems.", frozen)
            _check(frozen, _filesystems(guestInfo))
        return True
    except libvirt.libvirtError as errmsg:
        log.warning(errmsg)
        return False


def thaw(domObj: libvirt.virDomain) -> bool:
    """Thaw freezed filesystems"""
    log.debug("Attempting to thaw filesystems.")
    try:
        thawed = domObj.fsThaw()
        log.info("Thawed [%s] filesystems.", thawed)
        return True
    except libvirt.libvirtError as errmsg:
        log.warning(errmsg)
        return False
