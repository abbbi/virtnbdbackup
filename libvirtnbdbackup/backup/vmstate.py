#!/usr/bin/python3
"""
Copyright (C) 2026 Michael Ablassmeier <abi@grinser.de>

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

Capture small, mutable virtual machine state (UEFI NVRAM and the state
of emulated TPM devices) as close as possible to the point in time the
backup job is started.

The work is split in two steps:

 * plan(): parse the domain config and resolve/list the files on the
   hypervisor. This may be slow (remote ssh) and is done before the
   virtual machine is paused.
 * read(): read the planned files into memory. This is the only step
   executed while the virtual machine is paused (--pause), so the
   pause is kept as short as possible. Data is written to the backup
   target later on, after the virtual machine has been resumed.

Filesystem freeze via the guest agent does not prevent the guest from
altering NVRAM or TPM state, only pausing the virtual machine does.
Without --pause the files are read right after the backup job has been
started. swtpm replaces its state files atomically (write + rename),
so the captured data is never partially written.
"""
import os
import stat
import logging
from argparse import Namespace
from dataclasses import dataclass
from typing import List, Optional
from paramiko import SSHException
from libvirtnbdbackup import common as lib
from libvirtnbdbackup.virt import tpm
from libvirtnbdbackup.output.exceptions import OutputException
from libvirtnbdbackup.output.target import OutputTarget

log = logging.getLogger("vmstate")

# NVRAM may also be configured as block device or network
# resource: only capture regular files up to this size.
MAX_STATE_SIZE = 64 * 1024 * 1024

NVRAM = "nvram"
SWTPM = "swtpm"


@dataclass
class StateFile:
    """State file to be captured during backup"""

    kind: str
    # path on the hypervisor
    source: str
    # name of the file within the backup (without ident)
    name: str
    data: Optional[bytes] = None


def _stat(args: Namespace, path: str) -> os.stat_result:
    if args.sshClient:
        return args.sshClient.sftp.stat(path)  # type: ignore[return-value]
    return os.stat(path)


def _listdir(args: Namespace, path: str) -> List[str]:
    if args.sshClient:
        return args.sshClient.sftp.listdir(path)
    return os.listdir(path)


def _read(args: Namespace, path: str) -> bytes:
    if args.sshClient:
        with args.sshClient.sftp.open(path, "rb") as fh:
            return fh.read()
    with open(path, "rb") as fh:
        return fh.read()


def _isSmallFile(args: Namespace, path: str) -> bool:
    st = _stat(args, path)
    if st.st_mode is None or not stat.S_ISREG(st.st_mode):
        return False
    return (st.st_size or 0) <= MAX_STATE_SIZE


def _planNvram(args: Namespace) -> List[StateFile]:
    nvram = args.info.get(NVRAM)
    if not nvram:
        return []
    try:
        if not _isSmallFile(args, nvram):
            log.debug("NVRAM [%s] is not a regular file, not capturing.", nvram)
            return []
    except (OSError, SSHException) as e:
        log.debug("Unable to stat NVRAM file [%s]: [%s]", nvram, e)
        return []
    return [StateFile(NVRAM, nvram, os.path.basename(nvram))]


def _planTPM(args: Namespace, vmConfig: str, uuid: str) -> List[StateFile]:
    device = tpm.getDevice(vmConfig)
    if device is None:
        return []

    log.info("Emulated TPM device attached, including TPM state in backup.")
    if device.secret:
        log.warning(
            "TPM state is encrypted using libvirt secret [%s]: "
            "secret must be backed up separately.",
            device.secret,
        )

    try:
        path = tpm.statePath(args, device, uuid)
        if device.sourceType == "file":
            return [StateFile(SWTPM, path, tpm.STATEFILE)]

        files = [
            StateFile(SWTPM, os.path.join(path, name), name)
            for name in sorted(_listdir(args, path))
            if tpm.isStateFile(name)
        ]
    except (OSError, SSHException) as e:
        log.warning("Unable to access TPM state: [%s]", e)
        log.warning(
            "Backup must be executed as root or user with access to the TPM state."
        )
        return []

    if not files:
        log.warning("No TPM state files found in [%s].", path)
    return files


def plan(args: Namespace, vmConfig: str, uuid: str) -> List[StateFile]:
    """Collect state files to be captured during backup"""
    return _planNvram(args) + _planTPM(args, vmConfig, uuid)


def read(args: Namespace, stateFiles: List[StateFile]) -> None:
    """Read state files into memory"""
    for stateFile in stateFiles:
        try:
            stateFile.data = _read(args, stateFile.source)
            log.debug(
                "Captured [%s] bytes from [%s]", len(stateFile.data), stateFile.source
            )
        except (OSError, SSHException) as e:
            log.warning("Failed to read state file [%s]: [%s]", stateFile.source, e)


def captured(args: Namespace, kind: str, source: str) -> Optional[bytes]:
    """Return captured data for specified file, if any"""
    for stateFile in getattr(args, "vmState", []):
        if stateFile.kind == kind and stateFile.source == source:
            return stateFile.data
    return None


def write(outputTarget: OutputTarget, targetFile: str, data: bytes) -> None:
    """Write captured state to backup target"""
    with outputTarget.open(targetFile, "wb") as fh:
        fh.write(data)


def save(args: Namespace, outputTarget: OutputTarget) -> None:
    """Save captured TPM state to the backup target. NVRAM is handled
    along with the other boot configuration files."""
    for stateFile in getattr(args, "vmState", []):
        if stateFile.kind != SWTPM:
            continue
        if stateFile.data is None:
            log.warning("TPM state [%s] was not captured.", stateFile.source)
            continue
        targetFile = os.path.join(
            args.output, tpm.backupName(stateFile.name, str(lib.getIdent(args)))
        )
        try:
            write(outputTarget, targetFile, stateFile.data)
            log.info("Saved TPM state [%s] to: [%s]", stateFile.source, targetFile)
        except OutputException as e:
            log.warning("Failed to save TPM state: [%s]", e)
