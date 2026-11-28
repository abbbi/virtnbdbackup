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
import time
import logging
from argparse import Namespace
from typing import List
from libvirt import virDomain, libvirtError
from libvirtnbdbackup import virt
from libvirtnbdbackup.backup import vmstate
from libvirtnbdbackup.objects import DomainDisk
from libvirtnbdbackup.virt.exceptions import startBackupFailed


def start(
    args: Namespace,
    virtClient: virt.client,
    domObj: virDomain,
    disks: List[DomainDisk],
) -> bool:
    """Start backup job via libvirt API and capture virtual
    machine state files (NVRAM/TPM).

    If the virtual machine is paused, the state files are read
    while it is paused, so they are consistent with the disk
    state. Otherwise they are read right after the backup job
    has been started: filesystem freeze does not prevent the guest
    from altering them, so there is no use in extending the freeze.
    """

    paused: bool = False
    pausedAt: float = 0

    if args.pause is True and args.start_domain is False:
        try:
            domObj.suspend()
            pausedAt = time.monotonic()
            paused = True
            logging.info("Paused virtual machine.")
        except libvirtError as e:
            logging.warning("Attempting to pause VM failed: [%s]", e)

    try:
        if paused is True:
            vmstate.read(args, args.vmState)
        logging.info("Starting backup job.")
        virtClient.startBackup(
            args,
            domObj,
            disks,
        )
        logging.debug("Backup job started.")
        if paused is False:
            vmstate.read(args, args.vmState)
        return True
    except startBackupFailed as e:
        logging.error(e)
    finally:
        if paused is True:
            try:
                domObj.resume()
                logging.info(
                    "Resumed virtual machine after [%.3f] seconds.",
                    time.monotonic() - pausedAt,
                )
            except libvirtError as e:
                logging.warning("Attempting to resume VM failed: [%s]", e)

    return False
