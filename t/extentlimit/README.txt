Test for silent data loss during incremental backup with sparse detection
(default, without --no-sparse-detection).

For incremental backups the dirty bitmap meta context is queried together
with base:allocation to detect zeroed/trimmed regions. Qemu limits the
number of extents returned per meta context in one block status reply
(NBD_MAX_BLOCK_STATUS_EXTENTS = 131072). A highly fragmented allocation map
is cut short while the dirty bitmap reply covers the complete requested
range. If the extent handler does not track the processed offset per meta
context, the remaining part of the allocation map is never requested and
dirty data beyond that point is silently skipped.

The VM has no operating system, it only exists so libvirt can run the backup
job. The disk image is created with preallocation=metadata, so qemu reports
allocation status at host filesystem block granularity (4k). After the full
backup, the VM is stopped and 4k of data is written every 8k using qemu-io,
which is tracked by the persistent bitmap of the checkpoint. The incremental
backup is restored and compared against the original image.
