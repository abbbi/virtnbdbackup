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
import tempfile
import logging
from argparse import ArgumentTypeError, Namespace
from typing import Dict, List, Optional, Tuple
from libvirtnbdbackup import output
from libvirtnbdbackup import common as lib
from libvirtnbdbackup.objects import DomainDisk
from libvirtnbdbackup.output.target import OutputTarget
from libvirtnbdbackup.virt import xml
from libvirtnbdbackup.virt import disktype
from libvirtnbdbackup.exceptions import RestoreError

# interface type -> source attribute holding the host side name
INTERFACE_SOURCES = {"bridge": "bridge", "network": "network", "direct": "dev"}


def parseNetworkMappings(value: str) -> Dict[str, Tuple[Optional[str], str]]:
    """Parse comma-separated OLD:[TYPE=]NEW network mappings. Without
    TYPE, the interface type is kept."""
    mappings: Dict[str, Tuple[Optional[str], str]] = {}
    for mapping in value.split(","):
        old, separator, new = mapping.partition(":")
        old = old.strip()
        newType, typeSeparator, newName = new.strip().rpartition("=")
        newName = newName.strip()
        newType = newType.strip()
        if not separator or not old or not newName:
            raise ArgumentTypeError(
                "network mappings must use OLD:[TYPE=]NEW[,OLD:[TYPE=]NEW...]"
            )
        if typeSeparator and newType not in INTERFACE_SOURCES:
            raise ArgumentTypeError(
                f"unsupported interface type '{newType}', "
                f"use one of: {', '.join(INTERFACE_SOURCES)}"
            )
        if old in mappings:
            raise ArgumentTypeError(f"duplicate network mapping for '{old}'")
        mappings[old] = (newType or None, newName)

    return mappings


def parseNetworkRemovals(value: str) -> List[str]:
    """Parse comma-separated list of networks whose interfaces are removed"""
    names = [name.strip() for name in value.split(",")]
    if not all(names):
        raise ArgumentTypeError("network removal must use NAME[,NAME...]")
    return names


# interfaces attached to host side name $name, see INTERFACE_SOURCES
INTERFACE_XPATH = (
    "devices/interface["
    "(@type='bridge' and source/@bridge=$name) or "
    "(@type='network' and source/@network=$name) or "
    "(@type='direct' and source/@dev=$name)]"
)


def adjustNetworks(
    vmConfig: str,
    mappings: Dict[str, Tuple[Optional[str], str]],
    removals: List[str],
) -> bytes:
    """Remap or remove network interfaces by the bridge, network or
    device they are attached to. All interfaces are selected before
    any is changed, so mappings are not chained."""
    tree = xml.asTree(vmConfig)
    selected = {
        name: tree.xpath(INTERFACE_XPATH, name=name)
        for name in list(mappings) + removals
    }
    unknown = [name for name, interfaces in selected.items() if not interfaces]
    if unknown:
        raise RestoreError(
            "No interface attached to network: " + ", ".join(sorted(unknown))
        )

    for name in removals:
        for interface in selected[name]:
            logging.info("Removing interface attached to [%s]", name)
            interface.getparent().remove(interface)

    for name, (newType, newName) in mappings.items():
        for interface in selected[name]:
            source = interface.find("source")
            if newType is not None and newType != interface.get("type"):
                # other source attributes (mode, portgroup..) belong to the old type
                source.attrib.clear()
                interface.set("type", newType)
            ifType = interface.get("type")
            source.set(INTERFACE_SOURCES[ifType], newName)
            logging.info(
                "Change interface attached to [%s] to [%s] type [%s]",
                name,
                newName,
                ifType,
            )

    return xml.ElementTree.tostring(tree, encoding="utf8", method="xml")


def read(ConfigFile: str, inputSource: OutputTarget) -> str:
    """Read saved virtual machine config'"""
    try:
        with inputSource.open(ConfigFile, "rb") as configStream:
            return configStream.read().decode()
    except:
        logging.error("Can't read config file: [%s]", ConfigFile)
        raise


def changeVolumePathes(args: Namespace, vmConfig: str) -> bytes:
    """In case a virtual machine is using the volume based notation to
    configure disks, parsing the disk list from the configuration will
    fail because the volume is not existent anymore. Modify the disk
    setting from volume to file based before continuing to detect the
    attached disks. (#280)
    """
    tree = xml.asTree(vmConfig)
    for disk in tree.xpath("devices/disk"):
        dev = disk.xpath("target")[0].get("dev")
        diskType = disk.get("type")
        if diskType == "volume":
            source = disk.xpath("source")[0]
            disk.set("type", "file")
            volume = source.get("volume")
            volume = os.path.join(args.output, volume)
            source.set("file", volume)
            for attr in ["pool", "volume"]:
                source.attrib.pop(attr, None)
            logging.warning(
                "Disk [%s]: is using volume notation, overriding setting to [%s]",
                dev,
                volume,
            )

    return xml.ElementTree.tostring(tree, encoding="utf8", method="xml")


def removeDisk(vmConfig: str, excluded: str) -> bytes:
    """Remove disk from config, in case it has been excluded
    from the backup."""
    tree = xml.asTree(vmConfig)
    logging.info("Removing excluded disk [%s] from vm config.", excluded)
    try:
        target = tree.xpath(f"devices/disk/target[@dev='{excluded}']")[0]
        disk = target.getparent()
        disk.getparent().remove(disk)
    except IndexError:
        logging.warning("Removing excluded disk from config failed: no object found.")

    return xml.ElementTree.tostring(tree, encoding="utf8", method="xml")


def removeUuid(vmConfig: str) -> bytes:
    """Remove the auto generated UUID from the config file to allow
    for restore into new name"""
    tree = xml.asTree(vmConfig)
    try:
        logging.info("Removing uuid setting from vm config.")
        uuid = tree.xpath("uuid")[0]
        tree.remove(uuid)
    except IndexError:
        pass

    return xml.ElementTree.tostring(tree, encoding="utf8", method="xml")


def removeMacAddress(vmConfig: str) -> bytes:
    """Remove mac addresses configured for interfaces from the config file prior to define"""
    tree = xml.asTree(vmConfig)
    try:
        logging.info("Removing mac address settings from vm config.")
        interfaces = tree.xpath("/domain/devices/interface")
        if interfaces:
            logging.info("Removing mac address settings from vm config.")

        removed_count = 0
        for interface in interfaces:
            logging.info("Removing mac address for interface [%s]", removed_count)
            for mac in interface.xpath("./mac"):
                interface.remove(mac)
                removed_count += 1
    except IndexError:
        pass

    return xml.ElementTree.tostring(tree, encoding="utf8", method="xml")


def setVMName(args: Namespace, vmConfig: str) -> bytes:
    """Change / set the VM name to be restored"""
    tree = xml.asTree(vmConfig)
    name = tree.xpath("name")[0]
    if args.name is None and not name.text.startswith("restore"):
        domainName = f"restore_{name.text}"
        logging.info("Change VM name from [%s] to [%s]", name.text, domainName)
        name.text = domainName
    else:
        logging.info("Set name from [%s] to [%s]", name.text, args.name)
        name.text = args.name

    return xml.ElementTree.tostring(tree, encoding="utf8", method="xml")


def adjust(
    args: Namespace, restoreDisk: DomainDisk, vmConfig: str, targetFile: str
) -> bytes:
    """Adjust virtual machine configuration after restoring. Changes
    the paths to the virtual machine disks and attempts to remove
    components excluded during restore."""
    tree = xml.asTree(vmConfig)
    for disk in tree.xpath("devices/disk"):
        dev = disk.xpath("target")[0].get("dev")
        logging.debug("Handling target device: [%s]", dev)

        device = disk.get("device")
        driver = disk.xpath("driver")[0].get("type")

        if disktype.Optical(device, dev):
            logging.info("Removing device [%s], type [%s] from vm config", dev, device)
            disk.getparent().remove(disk)
            continue

        if disktype.Raw(driver, device) and args.raw is False:
            logging.warning(
                "Removing raw disk [%s] from vm config, use --raw to copy as is.",
                dev,
            )
            disk.getparent().remove(disk)
            continue

        if args.remove_skipped_disks and args.disk is not None and dev not in args.disk:
            logging.info(
                "Removing device [%s], from vm config: user requested skipping.", dev
            )
            disk.getparent().remove(disk)
            continue

        backingStore = disk.xpath("backingStore")
        if backingStore:
            logging.info("Removing existent backing store settings")
            disk.remove(backingStore[0])

        dataStore = disk.xpath("source/dataStore")
        if dataStore and dev == restoreDisk.target:
            sourceEl = disk.xpath("source/dataStore/source")[0]
            originalFile = sourceEl.get("file") or sourceEl.get("dev")
            if originalFile:
                relocatedDataFile = args.relocate_data_file.get(restoreDisk.target)
                if relocatedDataFile:
                    abspath = relocatedDataFile
                else:
                    abspath = os.path.join(
                        os.path.abspath(os.path.dirname(targetFile)),
                        os.path.basename(originalFile),
                    )
                logging.info(
                    "Adjusting dataStore setting for disk [%s] from [%s] to [%s]",
                    restoreDisk.target,
                    originalFile,
                    abspath,
                )
                if sourceEl.get("file") is not None:
                    sourceEl.set("file", abspath)
                elif sourceEl.get("dev") is not None:
                    sourceEl.set("dev", abspath)

        sourceMain = disk.xpath("source")[0]
        originalFile = sourceMain.get("file") or sourceMain.get("dev")

        if dev == restoreDisk.target:
            abspath = os.path.abspath(targetFile)
            logging.info(
                "Change target file for disk [%s] from [%s] to [%s]",
                restoreDisk.target,
                originalFile,
                abspath,
            )
            disk.xpath("source")[0].set("file", abspath)

            if sourceMain.get("file") is not None:
                sourceMain.set("file", abspath)
            elif sourceMain.get("dev") is not None:
                sourceMain.set("dev", abspath)

    return xml.ElementTree.tostring(tree, encoding="utf8", method="xml")


def restore(
    args: Namespace,
    vmConfig: str,
    adjustedConfig: bytes,
    targetFileName: str,
) -> None:
    """Restore either original or adjusted vm configuration
    to new directory"""
    targetFile = os.path.join(args.output, os.path.basename(targetFileName))
    if args.adjust_config is True:
        if args.sshClient:
            with tempfile.NamedTemporaryFile(delete=True) as fh:
                fh.write(adjustedConfig)
                lib.copy(args, fh.name, targetFile)
        else:
            with output.openfile(targetFile, "wb") as cnf:
                cnf.write(adjustedConfig)
            logging.info("Adjusted config placed in: [%s]", targetFile)
        if args.define is False:
            logging.info(
                "Use 'virsh -c %s define %s' to define VM", args.uri, targetFile
            )
    else:
        lib.copyFromSource(args, args.inputSource, vmConfig, targetFile)
        logging.info("Copied original vm config to [%s]", targetFile)
        logging.info("Note: virtual machine config must be adjusted manually.")
