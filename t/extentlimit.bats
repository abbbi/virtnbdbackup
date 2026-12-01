if [ -z "$TEST" ]; then
    echo ""
    echo "Missing required test env" >&2
    echo "export TEST=<dir> to run specified tests" >&2
    echo ""
    exit
fi

if [ -z "$TMPDIR" ]; then
    export TMPDIR=$(mktemp -d)
    chmod go+rwx $TMPDIR
fi

load $TEST/config.bash

setup() {
    aa-teardown >/dev/null || true
}

@test "Setup: create disk image with preallocation=metadata" {
    rm -f ${TMPDIR}/${VM_IMAGE}
    run qemu-img create -f qcow2 -o preallocation=metadata ${TMPDIR}/${VM_IMAGE} ${DISK_SIZE}
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Setup: Define and start test VM ${VM}" {
    virsh destroy ${VM} || true
    virsh undefine ${VM} --checkpoints-metadata || true
    cp ${VM}/${VM}.xml ${TMPDIR}/
    sed -i "s|__TMPDIR__|${TMPDIR}|g" ${TMPDIR}/${VM}.xml
    run virsh define ${TMPDIR}/${VM}.xml
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    run virsh start ${VM}
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Backup: create full backup" {
    run ../virtnbdbackup $OPT -d $VM -l full -o ${TMPDIR}/extentlimit
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Stop VM and write fragmented data tracked by the checkpoint bitmap" {
    run virsh destroy ${VM}
    [ "$status" -eq 0 ]
    size=$(qemu-img info --output=json ${TMPDIR}/${VM_IMAGE} | jq -r '."virtual-size"')
    for ((off = 0; off < size; off += WRITE_STEP)); do
        echo "write -q -P 0xab ${off} ${WRITE_SIZE}"
    done | qemu-io -f qcow2 ${TMPDIR}/${VM_IMAGE}
    [ "${PIPESTATUS[1]}" -eq 0 ]
}
@test "Verify image allocation map exceeds qemu extent limit per reply" {
    run bash -c "qemu-img map --output=json ${TMPDIR}/${VM_IMAGE} | jq length"
    echo "extents = ${output}" >&3
    [ "$status" -eq 0 ]
    [ "$output" -gt 131072 ]
}
@test "Start VM again" {
    run virsh start ${VM}
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Backup: create incremental backup" {
    run ../virtnbdbackup $OPT -d $VM -l inc -o ${TMPDIR}/extentlimit
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Stop VM" {
    run virsh destroy ${VM}
    [ "$status" -eq 0 ]
}
@test "Restore: restore disk image" {
    run ../virtnbdrestore -i ${TMPDIR}/extentlimit -o ${TMPDIR}/restore
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Compare restored disk image against original" {
    run qemu-img compare ${TMPDIR}/${VM_IMAGE} ${TMPDIR}/restore/${VM_IMAGE}
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Cleanup: undefine VM, remove images" {
    run virsh undefine ${VM} --checkpoints-metadata
    [ "$status" -eq 0 ]
    rm -rf ${TMPDIR}/${VM_IMAGE} ${TMPDIR}/extentlimit ${TMPDIR}/restore
}
