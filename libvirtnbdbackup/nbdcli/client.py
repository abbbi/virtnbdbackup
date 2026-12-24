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
import socket
import logging
from time import sleep
from typing import Any, Union
import nbd
from libvirtnbdbackup.nbdcli import exceptions
from libvirtnbdbackup.objects import Unix, TCP

log = logging.getLogger("nbd")


# pylint: disable=too-many-instance-attributes
class client:
    """Helper functions for NBD"""

    def __init__(self, cType: Union[Unix, TCP], no_sparse_detection: bool) -> None:
        """
        Connect NBD backend
        """
        self.cType = cType
        self._exportName = cType.exportName
        self._metaContext = ""
        if cType.metaContext != "":
            self._metaContext = cType.metaContext
        else:
            self._metaContext = nbd.CONTEXT_BASE_ALLOCATION
        self.maxRequestSize = 33554432
        self.minRequestSize = 65536
        self.no_sparse_detection = no_sparse_detection
        self.nbd = nbd.NBD()

        def debug(func: str, args: Any) -> None:
            """Write NBD debugging messages to logfile instead of
            stderr"""
            log.debug("%s: %s", func, args)

        self.nbd.set_debug_callback(debug)
        self.connection = None

    def _getBlockInfo(self) -> None:
        """Read maximum request/block size as advertised by the nbd
        server. This is the value which will then be used by default
        """
        maxSize = self.nbd.get_block_size(nbd.SIZE_MAXIMUM)
        if maxSize != 0:
            self.maxRequestSize = maxSize

        log.debug("Block size supported by NBD server: [%s]", maxSize)

    def _setKeepalive(self) -> None:
        """libnbd waits for replies with an infinite poll() and sets no
        keepalive on TCP sockets: if the network drops without the peer
        being able to send a RST (e.g. client IP address changes),
        requests block forever. Enable TCP keepalive and a user timeout
        on the socket libnbd uses, so the kernel fails the connection
        after the configured timeout and the pending libnbd request
        raises an error. Applies to TCP connections only."""
        timeout = getattr(self.cType, "timeout", 0)
        if timeout <= 0:
            return

        # dup() refers to the same socket: options set on it apply to
        # libnbd's file descriptor, closing it leaves libnbd's fd open.
        sock = socket.socket(fileno=os.dup(self.nbd.aio_get_fd()))
        try:
            if sock.family not in (socket.AF_INET, socket.AF_INET6):
                return
            # Start probing an idle connection well before the timeout
            # expires. Once probes are sent, TCP_USER_TIMEOUT decides
            # when the connection is dropped, not TCP_KEEPCNT.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            sock.setsockopt(
                socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, max(1, min(30, timeout // 4))
            )
            sock.setsockopt(
                socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, max(1, min(10, timeout // 12))
            )
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 6)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, timeout * 1000)
            log.debug("NBD connection timeout set to [%s] seconds.", timeout)
        except OSError as e:
            log.warning("Unable to set TCP keepalive on NBD connection: [%s]", e)
        finally:
            sock.close()

    def _connect(self) -> nbd.NBD:
        """Setup connection to NBD server endpoint, return
        connection handle
        """
        if self.cType.tls and not self.nbd.supports_tls():
            raise exceptions.NbdConnectionError(
                "Installed python nbd binding is missing required tls features."
            )

        try:
            if self.cType.tls:
                self.nbd.set_tls(nbd.TLS_REQUIRE)
            if self.no_sparse_detection is False:
                self.nbd.add_meta_context(nbd.CONTEXT_BASE_ALLOCATION)
            if self._metaContext != "":
                log.debug(
                    "Adding meta context to NBD connection: [%s]", self._metaContext
                )
                self.nbd.add_meta_context(self._metaContext)
            self.nbd.set_export_name(self._exportName)
            self.nbd.connect_uri(self.cType.uri)
        except nbd.Error as e:
            raise exceptions.NbdConnectionError(f"Unable to connect nbd server: {e}")

        self._setKeepalive()
        self._getBlockInfo()

        return self.nbd

    def connect(self) -> nbd.NBD:
        """Wait until NBD endpoint connection can be established. It can take
        some time until qemu-nbd process is running and reachable. Attempt to
        connect and fail if no connection can be established. In case of unix
        domain socket, wait until socket file is created by qemu-nbd."""
        log.info("Waiting until NBD server at [%s] is up.", self.cType.uri)
        for retry in range(20):
            sleep(1)
            if self.cType.backupSocket and not os.path.exists(self.cType.backupSocket):
                log.info("Waiting for NBD Server unix socket, Retry: %s", retry)
                continue

            try:
                connection = self._connect()
            except exceptions.NbdConnectionError as e:
                self.nbd = nbd.NBD()
                log.info("Waiting for NBD Server connection, Retry: %s [%s]", retry, e)
                continue

            log.info("Connection to NBD backend succeeded.")
            self.connection = connection
            return self

        raise exceptions.NbdConnectionTimeout(
            "Timeout during connection to NBD server backend."
        )

    def disconnect(self) -> None:
        """Close nbd connection handle"""
        self.nbd.shutdown()
