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
import sys
import glob
import json
import logging
import logging.handlers
import signal
import shutil
import pprint
import time
from threading import current_thread
from argparse import ArgumentParser, Namespace
from typing import Optional, List, Any, Union, Dict
from tqdm import tqdm
import colorlog

from libvirtnbdbackup import ssh
from libvirtnbdbackup.ssh.exceptions import sshError
from libvirtnbdbackup import output
from libvirtnbdbackup.output.exceptions import OutputException
from libvirtnbdbackup.output.target import OutputTarget
from libvirtnbdbackup.logcount import logCount
from libvirtnbdbackup.sparsestream import streamer
from libvirtnbdbackup.objects import Extent

log = logging.getLogger("lib")

logFormat = (
    "%(asctime)s %(levelname)s %(name)s %(module)s - %(funcName)s"
    " [%(threadName)s]: %(message)s"
)
logFormatColored = (
    "%(green)s%(asctime)s%(reset)s%(blue)s %(log_color)s%(levelname)s%(reset)s "
    "%(name)s %(module)s - %(funcName)s"
    " [%(threadName)s]: %(log_color)s %(message)s"
)

logDateFormat = "[%Y-%m-%d %H:%M:%S]"
defaultCheckpointName = "virtnbdbackup"

_jsonOutput = False


def setJsonOutput(enabled: bool) -> None:
    """Enable or disable JSON progress output"""
    global _jsonOutput  # pylint: disable=global-statement
    _jsonOutput = enabled


class JsonFormatter(logging.Formatter):
    """Format log records as one JSON object per line"""

    def format(self, record: logging.LogRecord) -> str:
        progress = getattr(record, "progress", None)
        if progress is not None:
            return json.dumps(
                {"time": self.formatTime(record, logDateFormat), **progress}
            )

        data = {
            "time": self.formatTime(record, logDateFormat),
            "event": "log",
            "level": record.levelname,
            "name": record.name,
            "module": record.module,
            "function": record.funcName,
            "thread": record.threadName,
            "message": record.getMessage(),
        }
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        return json.dumps(data)


class JsonProgress:  # pylint: disable=too-many-instance-attributes
    """Format disk progress stats as JSON object per line"""

    logInterval: float = 5.0

    def __init__(
        self,
        total: int = 0,
        desc: Optional[str] = None,
        diskName: str = "",
        diskSize: Optional[int] = None,
        disabled: bool = False,
    ):
        self.total = total  # Backup bytes
        self.desc = desc
        self.diskName = diskName
        self.diskSize = diskSize
        self.disabled = disabled

        self._closed = False
        self.n: float = 0
        self._lastN: float = 0
        self._start = time.monotonic()
        self._lastPrinted = self._start

        self._emit("start")

    def set_description(self, desc: Optional[str] = None, refresh: bool = True) -> None:
        """Set description, signature matches tqdm"""
        del refresh
        self.desc = desc

    def update(self, n: float = 0) -> None:
        """Add processed bytes, emit progress if interval elapsed"""
        self.n += n
        if self.disabled:
            return

        now = time.monotonic()
        if now - self._lastPrinted >= self.logInterval:
            self._emit()
            self._lastPrinted = now
            self._lastN = self.n

    def close(self) -> None:
        """Emit end event once"""
        if not self._closed:
            self._closed = True
            self._emit("end")

    def _emit(self, event_type: str = "progress") -> None:
        if self.disabled:
            return

        now = time.monotonic()

        totalElapsed = now - self._start

        if event_type == "end":
            elapsed, intervalBytes = totalElapsed, self.n
        else:
            elapsed, intervalBytes = now - self._lastPrinted, self.n - self._lastN

        bitrate = intervalBytes * 8 / elapsed if elapsed > 0 else 0.0

        pct = round((self.n / self.total * 100), 2) if self.total else 100.0

        payload = {
            "event": event_type,
            "totalBytes": self.total,
            "deliveredBytes": self.n,
            "bitsPerSec": round(bitrate, 2),
            "pct": pct,
            "elapsedSec": round(totalElapsed, 2),
        }

        if self.diskSize is not None:
            payload["diskSize"] = self.diskSize

        if self.diskName:
            payload["diskName"] = self.diskName

        log.info("progress", extra={"progress": payload})


def argparse(parser: ArgumentParser) -> Namespace:
    """Parse arguments"""
    return parser.parse_args()


def printVersion(version: str) -> None:
    """Print version and passed arguments"""
    log.info("Version: %s Arguments: %s", version, " ".join(sys.argv))


def humanize(num: float, suffix: str = "B") -> str:
    """Print size in human readable output"""
    for unit in ["", "Ki", "Mi", "Gi", "Ti", "Pi", "Ei", "Zi"]:
        if abs(num) < 1024.0:
            return f"{num:3.1f}{unit}{suffix}"
        num /= 1024.0
    return f"{num:.1f}Yi{suffix}"


def setThreadName(tn: str = "main") -> None:
    """Set thread name reported by logging function"""
    current_thread().name = tn


def setLogLevel(verbose: bool) -> int:
    """Set loglevel"""
    level = logging.INFO
    if verbose is True:
        level = logging.DEBUG

    return level


def sshSession(
    args: Namespace, remoteHost: str, mode: ssh.Mode = ssh.Mode.DOWNLOAD
) -> Union[ssh.client, None]:
    """Use ssh to copy remote files"""
    try:
        key_filename = getattr(args, "ssh_private_key", None)
        return ssh.client(remoteHost, args.ssh_user, args.ssh_port, mode, key_filename)
    except sshError as err:
        log.warning("Failed to setup SSH connection: [%s]", err)

    return None


def getLogFile(fileName: str) -> Optional[logging.FileHandler]:
    """Try setup log handler, if this fails, something is already
    wrong, but we can at least provide correct error message."""
    try:
        return logging.FileHandler(fileName)
    except OSError as e:
        logging.error("Failed to open logfile: [%s].", e)
        return None


def safeInfo(msg: str, *args: Any, **kwargs: Any) -> None:
    """Use tqdm redirect to not destroy progress bars

    stacklevel is only set on Python 3.8+, where logging supports it.
    """
    rootlog = logging.getLogger("")

    if sys.version_info >= (3, 8):
        kwargs.setdefault("stacklevel", 2)

    if _jsonOutput:
        rootlog.info(msg, *args, **kwargs)
        return

    try:
        from tqdm.contrib.logging import (  # pylint: disable=import-outside-toplevel
            logging_redirect_tqdm,
        )

    except (ModuleNotFoundError, TypeError):
        rootlog.info(msg, *args, **kwargs)
        return

    with logging_redirect_tqdm():
        rootlog.info(msg, *args, **kwargs)


def configLogger(
    args: Namespace, fileLog: Optional[logging.FileHandler], counter: logCount
) -> None:
    """Setup logging"""
    syslog = False
    try:
        syslog = args.syslog is True
    except AttributeError:
        pass
    jsonLog = getattr(args, "json", False) is True
    handler: List[Any]
    handler = [
        fileLog,
        counter,
    ]
    setJsonOutput(jsonLog)
    if fileLog is not None:
        fileLog.setFormatter(
            JsonFormatter() if jsonLog else logging.Formatter(logFormat, logDateFormat)
        )
        if jsonLog:
            fileLog.addFilter(lambda record: not hasattr(record, "progress"))
    stderrh = logging.StreamHandler(stream=sys.stderr)
    if jsonLog:
        stderrh.setFormatter(JsonFormatter())
    elif args.nocolor is False:
        formatter = colorlog.ColoredFormatter(
            logFormatColored,
            datefmt=logDateFormat,
            log_colors={
                "WARNING": "yellow",
                "ERROR": "red",
                "DEBUG": "cyan",
                "CRITICAL": "red",
            },
        )
        stderrh.setFormatter(formatter)
    if args.quiet is False:
        handler.append(stderrh)
    if syslog is True:
        syslogh = logging.handlers.SysLogHandler(address="/dev/log")
        if jsonLog:
            syslogh.setFormatter(JsonFormatter())
        handler.append(syslogh)
    logging.basicConfig(
        level=setLogLevel(args.verbose),
        format=logFormat,
        datefmt=logDateFormat,
        handlers=handler,
    )


def hasFullBackup(args: Namespace, outputTarget: Optional[OutputTarget] = None) -> int:
    """Check if full backup file exists in target directory"""
    if outputTarget is None:
        fullFiles = glob.glob(os.path.join(args.output, "*.full.data"))
    else:
        fullFiles = outputTarget.list(args.output, "*.full.data")
    return len(fullFiles) > 0


def exists(args: Namespace, filePath: str) -> bool:
    """Check if file exists either remotely or locally."""
    if args.sshClient:
        return args.sshClient.exists(filePath)

    return os.path.exists(filePath)


def targetIsEmpty(args: Namespace, outputTarget: Optional[OutputTarget] = None) -> bool:
    """Check if target directory does not include an backup
    already (no .data or .data.partial files)"""
    if outputTarget is not None:
        return len(outputTarget.list(args.output, "*.data*")) == 0

    if exists(args, args.output) and args.level in ("full", "copy", "auto"):
        dirList = glob.glob(os.path.join(args.output, "*.data*"))
        if len(dirList) > 0:
            return False

    return True


def getLatest(targetDir: str, search: str, key: Optional[int] = None) -> List[str]:
    """get the last backed up file matching search
    from the backupset, used to find latest vm config,
    data files or data files by disk.
    """
    ret: List[str] = []
    try:
        files = glob.glob(os.path.join(targetDir, f"{search}"))
        files.sort(key=os.path.getmtime)

        if key is not None:
            ret.append(files[key])
        else:
            ret = files

        log.debug("Sorted data files: \n%s", pprint.pformat(ret))
        return ret
    except IndexError:
        return []


def hasQcowDisks(diskList: List[Any]) -> bool:
    """Check if the list of attached disks includes at least one
    qcow image based disk, else checkpoint handling can be
    skipped and backup module falls back to type copy"""
    for disk in diskList:
        if disk.format.startswith("qcow"):
            return True

    return False


def copy(args: Namespace, source: str, target: str) -> None:
    """Copy file, handle exceptions"""
    try:
        if args.sshClient:
            args.sshClient.copy(source, target)
        else:
            shutil.copyfile(source, target)
    except OSError as e:
        log.warning("Failed to copy [%s] to [%s]: [%s]", source, target, e)
    except sshError as e:
        log.warning("Remote copy from [%s] to [%s] failed: [%s]", source, target, e)


def copyFromSource(
    args: Namespace, inputSource: OutputTarget, source: str, target: str
) -> None:
    """Copy a plugin input stream to a local or remote restore target."""
    try:
        with inputSource.open(source, "rb") as reader:
            if args.sshClient:
                destination = args.sshClient.sftp.open(target, "wb")
            else:
                destination = output.openfile(target, "wb")
            with destination:
                shutil.copyfileobj(reader, destination)
    except (OSError, OutputException, sshError) as e:
        log.warning("Failed to copy [%s] to [%s]: [%s]", source, target, e)


def listdir(args: Namespace, path: str) -> List[str]:
    """List directory contents either locally or remote"""
    if args.sshClient:
        return args.sshClient.sftp.listdir(path)

    return os.listdir(path)


def makedirs(args: Namespace, path: str, mode: int = 0o777) -> None:
    """Create directory including parent directories either
    locally or remote"""
    if not args.sshClient:
        os.makedirs(path, mode=mode, exist_ok=True)
        return

    missing = []
    while path not in ("", "/") and not exists(args, path):
        missing.append(path)
        path = os.path.dirname(path)
    for directory in reversed(missing):
        args.sshClient.sftp.mkdir(directory, mode)


def remove(args: Namespace, file: str) -> None:
    """Remove file either locally or remote"""
    try:
        if args.sshClient:
            args.sshClient.run(f"rm -f {file}")
        else:
            os.remove(file)
        log.debug("Removed: [%s]", file)
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("Failed to remove [%s]: [%s]", file, e)
    except sshError as e:
        log.warning("Remote remove failed: [%s]: [%s]", file, e)


def progressBar(  # pylint: disable=too-many-arguments
    total: int,
    desc: str,
    args: Namespace,
    count: int = 0,
    *,
    diskName: str = "",
    diskSize: Optional[int] = None,
) -> Union[tqdm, "JsonProgress"]:
    """Return a progress reporter: JsonProgress in JSON mode, otherwise a tqdm bar."""
    disabled = bool(getattr(args, "noprogress", False))

    if _jsonOutput:
        return JsonProgress(
            total=total,
            desc=desc,
            diskName=diskName,
            diskSize=diskSize,
            disabled=disabled,
        )

    return tqdm(
        total=total,
        desc=desc,
        unit="B",
        unit_scale=True,
        unit_divisor=1024,
        disable=disabled,
        position=count,
        leave=False,
    )


def killProc(pid: int) -> bool:
    """Attempt kill PID"""
    log.debug("Killing PID: %s", pid)
    while True:
        try:
            os.kill(pid, signal.SIGTERM)
            return True
        except ProcessLookupError:
            return True


def getIdent(args: Namespace) -> Union[str, int]:
    """Used to get an unique identifier for target files,
    usually checkpoint name is used, but if no checkpoint
    is created, we use timestamp"""
    try:
        ident = args.cpt.name
    except AttributeError:
        ident = int(time.time())
    if args.level == "diff":
        ident = int(time.time())
    if args.level == "copy":
        ident = "copy"

    return ident


def dumpExtentJson(extents: List[Extent]) -> str:
    """Dump extent object as json"""
    extList = []
    for extent in extents:
        ext = {}
        ext["start"] = extent.offset
        ext["length"] = extent.length
        ext["data"] = extent.data
        extList.append(ext)

    return json.dumps(extList, indent=4, sort_keys=True)


def dumpMetaData(
    dataFile: str, stream: streamer.SparseStream, inputSource: OutputTarget
) -> Dict[str, str]:
    """read metadata header"""
    with inputSource.open(dataFile, "rb") as reader:
        _, _, length = stream.readFrame(reader)
        return stream.loadMetadata(reader.read(length))


def isCompressed(meta: Dict[str, str]) -> bool:
    """Return true if stream is compressed"""
    try:
        version = meta["stream-version"] == 2
    except KeyError:
        version = meta["streamVersion"] == 2

    if version:
        if meta["compressed"] is not False:
            return True

    return False
