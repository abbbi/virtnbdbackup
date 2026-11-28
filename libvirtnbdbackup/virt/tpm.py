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

Helpers for emulated (swtpm based) TPM devices: locate the state
written by swtpm on the hypervisor and name it within the backup.
"""
import os
import re
import logging
from argparse import Namespace
from dataclasses import dataclass
from typing import Optional, Tuple
from libvirtnbdbackup.virt import xml

log = logging.getLogger("tpm")

# Default state directories used by libvirt for system and
# session instances, the domain UUID is appended.
SYSTEM_STATE_DIR = "/var/lib/libvirt/swtpm"
SESSION_STATE_DIR = ".config/libvirt/qemu/swtpm"

# Prefix used for TPM state files within the backup target.
BACKUP_PREFIX = "swtpm-"
# Name used if swtpm stores its state in a single file
# (<source type='file'>) instead of a directory.
STATEFILE = "statefile"
# Files written by swtpm to its state directory that are part
# of the TPM state. Lock and temporary files are skipped.
STATE_FILE_RE = r"tpm[0-9.]*-[0-9]+\.(?:permall|volatilestate|savestate)"
_STATE_FILE = re.compile(rf"^{STATE_FILE_RE}$")
_BACKUP_FILE = re.compile(rf"^{BACKUP_PREFIX}({STATE_FILE_RE}|{STATEFILE})\.(.+)$")


@dataclass
class TPMDevice:
    """Emulated TPM device attached to a virtual machine"""

    version: str
    # "dir" or "file": how swtpm stores its state
    sourceType: str
    # explicit state location configured within the domain
    # config, empty if libvirt default location is used
    sourcePath: str
    # state is encrypted using a libvirt secret
    secret: str


def getDevice(vmConfig: str) -> Optional[TPMDevice]:
    """Return emulated TPM device configured for the virtual machine.
    Passthrough devices hold no state and are ignored."""
    tree = xml.asTree(vmConfig)
    for device in tree.xpath("devices/tpm"):
        backend = device.find("backend")
        if backend is None or backend.get("type") != "emulator":
            log.debug("Ignoring non emulated TPM device.")
            continue

        sourceType = "dir"
        sourcePath = ""
        source = backend.find("source")
        if source is not None and source.get("path"):
            sourceType = source.get("type", "dir")
            sourcePath = source.get("path")

        secret = ""
        encryption = backend.find("encryption")
        if encryption is not None:
            secret = encryption.get("secret", "")

        return TPMDevice(
            version=backend.get("version", "2.0"),
            sourceType=sourceType,
            sourcePath=sourcePath,
            secret=secret,
        )

    return None


def isSession(uri: str) -> bool:
    """Check if libvirt connection points to session instance"""
    return uri.rstrip("/").endswith("/session")


def stateBaseDir(args: Namespace) -> str:
    """Return base directory libvirt uses to store swtpm state.
    For session instances this is located in the home directory of
    the user on the hypervisor."""
    if not isSession(args.uri):
        return SYSTEM_STATE_DIR
    if args.sshClient:
        home = args.sshClient.sftp.normalize(".")
    else:
        home = os.path.expanduser("~")
    return os.path.join(home, SESSION_STATE_DIR)


def statePath(args: Namespace, device: TPMDevice, uuid: str) -> str:
    """Return path to state directory (or file) for the TPM device"""
    if device.sourcePath:
        return device.sourcePath
    versionDir = "tpm1.2" if device.version == "1.2" else "tpm2"
    return os.path.join(stateBaseDir(args), uuid, versionDir)


def isStateFile(name: str) -> bool:
    """Check if file in swtpm state directory is part of the TPM state"""
    return _STATE_FILE.match(name) is not None


def backupName(name: str, ident: str) -> str:
    """Return filename for TPM state file within backup"""
    return f"{BACKUP_PREFIX}{name}.{ident}"


def parseBackupName(fileName: str) -> Optional[Tuple[str, str]]:
    """Return (state file name, backup ident) for TPM state file in backup"""
    match = _BACKUP_FILE.match(os.path.basename(fileName))
    if match is None:
        return None
    return match.group(1), match.group(2)
