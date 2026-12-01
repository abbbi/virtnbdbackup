VM="extentlimit"
VM_IMAGE="extentlimit.qcow2"
# virtual disk size: must be large enough so the base:allocation
# reply for one block status request exceeds qemu's limit of
# 131072 extents (NBD_MAX_BLOCK_STATUS_EXTENTS)
DISK_SIZE="1G"
# write pattern: 4k of data every 8k -> 2 extents per 8k
WRITE_SIZE=4096
WRITE_STEP=8192
