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

Restore state of emulated (swtpm based) TPM devices.
"""
import os
import logging
from argparse import Namespace
from typing import Dict, List, Optional
from libvirt import virDomain
from paramiko import SSHException
from libvirtnbdbackup import common as lib
from libvirtnbdbackup.virt import tpm
from libvirtnbdbackup.virt import xml

log = logging.getLogger("restore")


def identFromConfig(configFile: str) -> str:
    """Return backup ident from config file name (vmconfig.<ident>.xml)"""
    name = os.path.basename(configFile)
    prefix, suffix = "vmconfig.", ".xml"
    if name.startswith(prefix) and name.endswith(suffix):
        return name[len(prefix) : -len(suffix)]
    return ""


def select(backupFiles: List[str], ident: str) -> Dict[str, str]:
    """Select TPM state files matching backup ident. Backup files are
    expected to be sorted by modification time. If no files match the
    ident (diff backups use a timestamp as ident), the latest set of
    files is used. Returns dict: state file name -> backup file"""
    parsed = []
    for backupFile in backupFiles:
        result = tpm.parseBackupName(backupFile)
        if result is not None:
            parsed.append((backupFile, result[0], result[1]))

    if not parsed:
        return {}

    if not any(fileIdent == ident for _, _, fileIdent in parsed):
        latest = parsed[-1][2]
        log.info(
            "No TPM state found for backup [%s], using latest: [%s]", ident, latest
        )
        ident = latest

    return {name: path for path, name, fileIdent in parsed if fileIdent == ident}


def _exists(args: Namespace, path: str) -> bool:
    if not lib.exists(args, path):
        return False
    if args.sshClient:
        return len(args.sshClient.sftp.listdir(path)) > 0
    return not os.path.isdir(path) or len(os.listdir(path)) > 0


def _makedirs(args: Namespace, path: str) -> None:
    if not args.sshClient:
        os.makedirs(path, mode=0o700, exist_ok=True)
        return
    parts = []
    while path not in ("", "/") and not args.sshClient.exists(path):
        parts.append(path)
        path = os.path.dirname(path)
    for part in reversed(parts):
        args.sshClient.sftp.mkdir(part, 0o700)


def _domainUuid(vmConfig: str, domObj: Optional[virDomain]) -> str:
    if domObj is not None:
        return domObj.UUIDString()
    uuid = xml.asTree(vmConfig).find("uuid")
    if uuid is not None and uuid.text:
        return uuid.text
    return ""


def restore(
    args: Namespace,
    configFile: str,
    vmConfig: str,
    domObj: Optional[virDomain] = None,
) -> None:
    """Restore TPM state files to the location used by libvirt for
    the (restored) virtual machine. If the location is unknown,
    because the virtual machine has not been defined and its UUID
    removed from the config, the files are placed in the output
    directory instead."""
    device = tpm.getDevice(vmConfig)
    if device is None:
        return

    backupFiles = select(
        args.inputSource.list(args.input, f"{tpm.BACKUP_PREFIX}*"),
        identFromConfig(configFile),
    )
    if not backupFiles:
        log.warning("Emulated TPM device configured but no TPM state found in backup.")
        return

    if device.secret:
        log.warning(
            "TPM state is encrypted: libvirt secret [%s] must exist on target system.",
            device.secret,
        )

    uuid = _domainUuid(vmConfig, domObj)
    if not uuid and not device.sourcePath:
        for name, backupFile in backupFiles.items():
            targetFile = os.path.join(args.output, f"{tpm.BACKUP_PREFIX}{name}")
            lib.copyFromSource(args, args.inputSource, backupFile, targetFile)
            log.info("Restored TPM state [%s] to: [%s]", name, targetFile)
        log.info(
            "Copy TPM state to [%s] after defining the virtual machine.",
            tpm.statePath(args, device, "<uuid>"),
        )
        return

    try:
        path = tpm.statePath(args, device, uuid)
        if _exists(args, path):
            log.warning("TPM state [%s] already exists, skipping.", path)
            return
        if device.sourceType == "file":
            targets = {tpm.STATEFILE: path}
            _makedirs(args, os.path.dirname(path))
        else:
            targets = {name: os.path.join(path, name) for name in backupFiles}
            _makedirs(args, path)
    except (OSError, SSHException) as e:
        log.warning("Unable to restore TPM state to [%s]: [%s]", path, e)
        return

    for name, targetFile in targets.items():
        if name not in backupFiles:
            log.warning("TPM state [%s] not found in backup.", name)
            continue
        log.info("Restoring TPM state [%s] to: [%s]", name, targetFile)
        lib.copyFromSource(args, args.inputSource, backupFiles[name], targetFile)
