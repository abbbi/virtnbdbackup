if [ -z "$TEST" ]; then
    echo ""
    echo "Missing required test env" >&2
    echo "export TEST=<dir> to run specified tests" >&2
    echo ""
    exit
fi

if [ -e /root/agent ]; then
    source /root/agent > /dev/null
fi

if [ -z "$TMPDIR" ]; then
    export TMPDIR=$(mktemp -d)
    chmod go+rwx $TMPDIR
fi

load $TEST/config.bash

if [ ! -z $HAS_RAW ] && [ -z $OPT ]; then
    export OPT="--raw"
    echo "Raw disk attached Additional options: $OPT" >&2
fi


# path to swtpm state file of virtual machine
tpmState() {
    echo "/var/lib/libvirt/swtpm/$(virsh domuuid $1)/tpm2/tpm2-00.permall"
}

setup() {
 aa-teardown >/dev/null || true
 DISKS=$(virsh -q domblklist ${VM} | grep -v cdrom | awk '{print $1}' | wc -l)
 export DISK_COUNT=$DISKS

}

@test "Setup / download vm image $VM_IMAGE to ${TMPDIR}/" {
    if [ -e ${VM_IMAGE}.gz ]; then
        gunzip -fk ${VM_IMAGE}.gz > ${VM_IMAGE}
    fi
    cp ${VM_IMAGE} ${TMPDIR}
    if [ ! -z ${VM_UEFI_VARS} ]; then
        rm -f /tmp/UEFI.fd /tmp/UEFI_VARS.fd
        # simulates firmware even tho its empty.
        truncate -s 4096 /tmp/UEFI.fd
        zcat ${VM_UEFI_VARS} >> /tmp/UEFI_VARS.fd
    fi
}

@test "Setup: Define and start test VM ${VM}" {
    virsh destroy ${VM} || true
    echo "output = ${output}"
    virsh undefine ${VM} --remove-all-storage --checkpoints-metadata || true
    echo "output = ${output}"
    cp ${VM}/${VM}.xml ${TMPDIR}/
    touch ${TMPDIR}/cdrom
    touch ${TMPDIR}/cdrom_floppy
    sed -i "s|__TMPDIR__|${TMPDIR}|g" ${TMPDIR}/${VM}.xml
    run virsh define ${TMPDIR}/${VM}.xml
    echo "output = ${output}"
    run virsh start ${VM}
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    echo "output = ${output}"
}

@test "TPM: swtpm state for ${VM} must exist" {
    [ -z $VM_TPM ] && skip "skipping"
    STATE=$(tpmState $VM)
    echo "state = ${STATE}"
    [ -s "${STATE}" ]
}
@test "TPM: backup must include TPM state" {
    [ -z $VM_TPM ] && skip "skipping"
    rm -rf ${TMPDIR}/tpm
    run ../virtnbdbackup -d $VM -l copy -o ${TMPDIR}/tpm
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [[ "${output}" =~ "Emulated TPM device attached, including TPM state in backup" ]]
    [[ "${output}" =~ "Saved TPM state" ]]
    cmp "$(tpmState $VM)" ${TMPDIR}/tpm/swtpm-tpm2-00.permall.copy
    [ -e ${TMPDIR}/tpm/UEFI_VARS.fd ]
    cmp /tmp/UEFI_VARS.fd ${TMPDIR}/tpm/UEFI_VARS.fd
}
@test "TPM: backup with --pause must capture TPM state while vm is paused" {
    [ -z $VM_TPM ] && skip "skipping"
    rm -rf ${TMPDIR}/tpm-pause
    run ../virtnbdbackup -d $VM -l copy --pause -o ${TMPDIR}/tpm-pause
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [[ "${output}" =~ "Paused virtual machine" ]]
    [[ "${output}" =~ "Resumed virtual machine after" ]]
    cmp "$(tpmState $VM)" ${TMPDIR}/tpm-pause/swtpm-tpm2-00.permall.copy
    run virsh domstate $VM
    [[ "${output}" =~ "running" ]]
}
@test "TPM: restore must place TPM state for vm in output directory if not defined" {
    [ -z $VM_TPM ] && skip "skipping"
    rm -rf ${TMPDIR}/tpm-restore
    run ../virtnbdrestore -c -i ${TMPDIR}/tpm -o ${TMPDIR}/tpm-restore
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    cmp ${TMPDIR}/tpm/swtpm-tpm2-00.permall.copy ${TMPDIR}/tpm-restore/swtpm-tpm2-00.permall
}
@test "TPM: restore must not overwrite existing TPM state" {
    [ -z $VM_TPM ] && skip "skipping"
    rm -rf ${TMPDIR}/tpm-restore
    run ../virtnbdrestore -i ${TMPDIR}/tpm -o ${TMPDIR}/tpm-restore
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [[ "${output}" =~ "already exists, skipping" ]]
}
@test "TPM: restore and define vm must restore TPM state, vm must start with restored state" {
    [ -z $VM_TPM ] && skip "skipping"
    rm -rf ${TMPDIR}/tpm-restore
    run ../virtnbdrestore -Dc --name restoretpm -i ${TMPDIR}/tpm -o ${TMPDIR}/tpm-restore
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    STATE=$(tpmState restoretpm)
    echo "state = ${STATE}"
    [ "$(virsh domuuid restoretpm)" != "$(virsh domuuid $VM)" ]
    cmp ${TMPDIR}/tpm/swtpm-tpm2-00.permall.copy ${STATE}
    run virsh start restoretpm
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    # libvirt must not have replaced restored state with new one (swtpm_setup)
    cmp ${TMPDIR}/tpm/swtpm-tpm2-00.permall.copy ${STATE}
    run virsh destroy restoretpm
    run virsh undefine restoretpm --keep-nvram --tpm
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}

@test "Error handling: strict mode must change exit code if warning happens during backup" {
    run ../virtnbdbackup -d $VM -l copy --strict -o ${TMPDIR}/strict
    echo "output = ${output}"
    [ "$status" -eq 2 ]
}
@test "Checkpoints: Full backup must remove existing checkpoints" {
    [ -z $INCTEST ] && skip "skipping"
    virsh checkpoint-create-as $VM --name virtnbdbackup.0 --diskspec sda > /dev/null
    virsh checkpoint-create-as $VM --name virtnbdbackup.1 --diskspec sda > /dev/null
    ../virtnbdbackup -d $VM -l full -o ${TMPDIR}/remove-checkpoints
    run virsh checkpoint-delete $VM --checkpointname virtnbdbackup.1
    [ "$status" -eq 1 ]
    run virsh checkpoint-delete $VM --checkpointname virtnbdbackup.0
    [ "$status" -eq 0 ]
}
@test "Start backup job and nbd endpoint to create reference image" {
    rm -rf $BACKUPSET
    run ../virtnbdbackup -t raw $OPT -d $VM -s -o $BACKUPSET --socketfile ${TMPDIR}/sock
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Create reference backup image using qemu-img convert to $BACKUPSET" {
    for disk in $(virsh -q domblklist ${VM} | grep -v cdrom | awk '{print $1}'); do
        run qemu-img convert -f raw nbd+unix:///${disk}?socket=${TMPDIR}/sock -O raw $QEMU_FILE.${disk}
        echo "output = ${output}"
        [ "$status" -eq 0 ]
    done
}
@test "Active backup job must be detected" {
    run ../virtnbdbackup -d $VM -s -o -
    echo "output = ${output}"
    [ "$status" -eq 1 ]
}
@test "Stop backup job and nbd endpoint" {
    run ../virtnbdbackup -t raw -d $VM -k -o $BACKUPSET
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Extent: Query extents using qemu tools" {
    rm -rf ${TMPDIR}/extentquery
    run ../virtnbdbackup -q -l copy -d $VM -o ${TMPDIR}/extentquery -p
    echo "output = ${output}"
    [[ "$output" =~ "$EXTENT_OUTPUT1" ]]
    [[ "$output" =~ "$EXTENT_OUTPUT2" ]]
    [[ "$output" =~ "$EXTENT_OUTPUT3" ]]
}
@test "Extent: Query extents using extent handler" {
    rm -rf ${TMPDIR}/extentquery
    run ../virtnbdbackup -l copy -d $VM -o ${TMPDIR}/extentquery -p
    echo "output = ${output}"
    [[ "$output" =~ "$EXTENT_OUTPUT1" ]]
    [[ "$output" =~ "$EXTENT_OUTPUT2" ]]
    [[ "$output" =~ "$EXTENT_OUTPUT3" ]]
}
@test "Backup raw using virtnbdbackup, query extents with extenthandler" {
    rm -rf $BACKUPSET
    run ../virtnbdbackup -l copy $OPT -t raw -d $VM -o $BACKUPSET
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [[ "$output" =~ "Creating full provisioned" ]]
}
@test "Compare backup image contents against reference image" {
    for disk in $(virsh -q domblklist ${VM} | grep -v cdrom | awk '{print $1}'); do
        echo "Disk:${disk}" >&3
        run cmp -b $QEMU_FILE.${disk} "${BACKUPSET}/${disk}.copy.data"
        echo "output = ${output}"
        [ "$status" -eq 0 ]
    done
}
@test "Backup raw using virtnbdbackup, query extents with qemu-img" {
    rm -rf $BACKUPSET
    run ../virtnbdbackup -l copy -q -t raw -d $VM -o $BACKUPSET
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Compare backup image, extents queried via qemu tools" {
    if [ -z $HAS_RAW ]; then
        for disk in $(virsh -q domblklist ${VM} | grep -v cdrom | awk '{print $1}'); do
            run cmp -b $QEMU_FILE.${disk} "${BACKUPSET}/${disk}.copy.data"
            echo "output = ${output}"
            [ "$status" -eq 0 ]
        done
    else
        run cmp -b $QEMU_FILE.sda "${BACKUPSET}/sda.copy.data"
        echo "output = ${output}"
        [ "$status" -eq 0 ]
    fi
}
@test "Backup in stream format, exclude one disk"  {
    [ $DISK_COUNT -lt 2 ] && skip "vm has only one disk"
    run ../virtnbdbackup -l copy -x sdb -d $VM -o "${BACKUPSET}_exclude"
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [[ "$output" =~ "Excluding disk [sdb]" ]]
    [ ! -e "${BACKUPSET}_exclude/sdb.copy.data" ]
}
@test "Backup in stream format"  {
    rm -rf $BACKUPSET
    run ../virtnbdbackup -l copy -d $VM -o $BACKUPSET
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Compute checksums using virtnbdrestore verify"  {
    rm -rf $BACKUPSET
    run ../virtnbdbackup -l copy -d $VM -o $BACKUPSET
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    run ../virtnbdrestore -i $BACKUPSET -o verify
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Backup in stream format, use include option"  {
    [ $DISK_COUNT -lt 2 ] && skip "vm has only one disk"
    rm -rf $BACKUPSET
    run ../virtnbdbackup -l copy -d $VM -i sda $OPT -o $BACKUPSET
    [ "$status" -eq 0 ]
    [[ "$output" =~ "as requested: does not match disk" ]]
}
@test "Backup in stream format, check if multiple writers are used"  {
    [ $DISK_COUNT -lt 2 ] && skip "vm has only one disk"
    rm -rf $BACKUPSET
    run ../virtnbdbackup -l copy -d $VM $OPT -o $BACKUPSET
    [ "$status" -eq 0 ]
    [[ "$output" =~ "Concurrent backup processes: [2]" ]]

    if [ ! -z $HAS_RAW ]; then
        [[ "$output" =~ "Creating full provisioned raw back" ]]
    fi
}
@test "Backup in stream format, limit writer to 1"  {
    [ $DISK_COUNT -lt 2 ] && skip "vm has only one disk"
    rm -rf $BACKUPSET
    run ../virtnbdbackup -l copy $OPT -d $VM -w 1 -o $BACKUPSET
    [ "$status" -eq 0 ]
    [[ "$output" =~ "Concurrent backup processes: [1]" ]]
}
toOut() {
    # for some reason bats likes to hijack stdout which results
    # in data being read into memory  ... helper function works
    # around this issue.
    ../virtnbdbackup -l full -d $VM -i sda -o - > ${TMPDIR}/backup.zip
}
@test "Full Backup in stream format, single disk write to stdout, check zip contents"  {
    rm -f ${TMPDIR}/backup.zip
    export PYTHONUNBUFFERED=True
    run toOut
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [ -e ${TMPDIR}/backup.zip ]
    unzip -l ${TMPDIR}/backup.zip | grep sda.full.data
    [ "$status" -eq 0 ]
    unzip -l ${TMPDIR}/backup.zip | grep vmconfig.virtnbdbackup
    [ "$status" -eq 0 ]
    unzip -l ${TMPDIR}/backup.zip | grep backup.full..*.log
    [ "$status" -eq 0 ]
    unzip -l ${TMPDIR}/backup.zip | grep "${VM}.cpt"
    [ "$status" -eq 0 ]
    unzip -l ${TMPDIR}/backup.zip | grep checkpoints
    [ "$status" -eq 0 ]
    unzip -l ${TMPDIR}/backup.zip | grep "qcow.json"
    [ "$status" -eq 0 ]
    if [ ! -z ${VM_UEFI_VARS} ]; then
        echo "output = ${output}"
        unzip -l ${TMPDIR}/backup.zip | grep UEFI.fd
        [ "$status" -eq 0 ]
        unzip -l ${TMPDIR}/backup.zip | grep UEFI_VARS
        [ "$status" -eq 0 ]
    fi
    if [ ! -z ${VM_TPM} ]; then
        unzip -l ${TMPDIR}/backup.zip | grep swtpm-tpm2-00.permall
    fi
}
@test "Dump metadata information" {
    run ../virtnbdrestore -i $BACKUPSET -a dump -o /dev/null --logfile ${TMPDIR}/dumpmetadata.log
    echo "output = ${output}"
    [[ "$output" =~ "$DATA_SIZE" ]]
    [[ "$output" =~ "$VIRTUAL_SIZE" ]]
}
@test "Restore stream format"  {
    run ../virtnbdrestore $OPT -i $BACKUPSET -o $RESTORESET --logfile ${TMPDIR}/restorestream.log
    echo "output = ${output}"
    [[ "$output" =~ "End of stream" ]]
    [ "$status" -eq 0 ]
}
@test "Convert restored qcow2 image to RAW image, compare with reference image"  {
    if [ -z $HAS_RAW ]; then
        for disk in $(virsh -q domblklist ${VM} | grep -v cdrom | awk '{print $1}'); do
            FILENAME="${VM}-${disk}.qcow2"
            echo $FILENAME >&3
            run qemu-img convert -f qcow2 -O raw $RESTORESET/${FILENAME} $RESTORESET/${disk}.raw
            echo "output = ${output}"
            [ "$status" -eq 0 ]
            run cmp $QEMU_FILE.${disk} $RESTORESET/${disk}.raw
            echo "output = ${output}"
            [ "$status" -eq 0 ]
        done
    else
        # restore includes raw files, must not be converted
        FILENAME="${VM}-sda.qcow2"
        echo $FILENAME >&3
        run qemu-img convert -f qcow2 -O raw $RESTORESET/${FILENAME} $RESTORESET/sda.raw
        echo "output = ${output}"
        [ "$status" -eq 0 ]
        run cmp $QEMU_FILE.sda $RESTORESET/sda.raw
        echo "output = ${output}"
        [ "$status" -eq 0 ]
        run cmp $QEMU_FILE.sdb $RESTORESET/${VM}-sdb.qcow2
        [ "$status" -eq 0 ]
    fi
}

# compression
@test "Backup in stream format: with and without compression, restore both and compare results"  {
    BACKUPSET_COMPRESSED="${TMPDIR}/testset_compressed"

    RESTOREDIR="${TMPDIR}/restore_uncompressed"
    RESTOREDIR_COMPRESSED="${TMPDIR}/restore_compressed"

    rm -rf $BACKUPSET $BACKUPSET_COMPRESSED

    run ../virtnbdbackup -l copy -d $VM -o $BACKUPSET
    echo "output = ${output}"
    [ "$status" -eq 0 ]

    run ../virtnbdbackup -l copy -d $VM -o $BACKUPSET_COMPRESSED --compress
    echo "output = ${output}"
    [[ "${output}" =~  "Compression enabled" ]]
    [ "$status" -eq 0 ]

    run ../virtnbdrestore -i $BACKUPSET_COMPRESSED -o $RESTOREDIR -n -v
    echo "output = ${output}"
    [[ ! "${output}" =~  "Compression enabled" ]]
    [ "$status" -eq 0 ]

    run ../virtnbdrestore -i $BACKUPSET_COMPRESSED -o $RESTOREDIR_COMPRESSED -n -v
    echo "output = ${output}"
    [ "$status" -eq 0 ]

    FILENAME=$(basename ${VM_IMAGE})

    run cmp ${TMPDIR}/restore_uncompressed/${FILENAME} ${TMPDIR}/restore_compressed/${FILENAME}
    echo "output = ${output}"
    [ "$status" -eq 0 ]

    rm -rf $RESTOREDIR $RESTOREDIR_COMPRESSED
}

# test for incremental backup

@test "Incremental Setup: Prepare test for incremental backup" {
    [ -z $INCTEST ] && skip "skipping"
    command -v guestmount || exit 1
    rm -rf ${TMPDIR}/inctest
}
@test "Incremental Backup: incremental backup must fail without any checkpoints" {
    [ -z $INCTEST ] && skip "skipping"
    run ../virtnbdbackup -d $VM -l inc -o ${TMPDIR}/inctest
    echo "output = ${output}"
    [ "$status" -eq 1 ]
    rm -rf ${TMPDIR}/inctest
}
@test "Backup: incremental backup must fail if third party checkpoint exists" {
    [ -z $INCTEST ] && skip "skipping"
    run virsh checkpoint-create-as $VM --name "external" --diskspec sda
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    run ../virtnbdbackup -d $VM -l inc -o ${TMPDIR}/ext-checkpoint
    echo "output = ${output}"
    [[ "$output" =~ "Foreign checkpoint found" ]]
    [ "$status" -eq 1 ]
    run virsh checkpoint-delete $VM "external"
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    rm -rf ${TMPDIR}/ext-checkpoint
}
@test "Backup: full backup must fail if third party checkpoint exists" {
    [ -z $INCTEST ] && skip "skipping"
    run virsh checkpoint-create-as $VM --name "external" --diskspec sda
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    run ../virtnbdbackup -v -d $VM -l full -o ${TMPDIR}/ext-checkpoint-full
    echo "output = ${output}"
    [[ "$output" =~ "Foreign checkpoint found" ]]
    [ "$status" -eq 1 ]
    run virsh checkpoint-delete $VM "external"
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    rm -rf ${TMPDIR}/ext-checkpoint
}
@test "Backup: test backup in transient environment" {
    [ -z $INCTEST ] && skip "skipping"
    run ../virtnbdbackup -d $VM -l full -o ${TMPDIR}/transient -C  ${TMPDIR}/transient_checkpoints
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    # remove the checkpoint metadata
    run virsh checkpoint-delete $VM --checkpointname virtnbdbackup.0 --metadata
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    # create inc backup, must recreate checkpoints.
    run ../virtnbdbackup -d $VM -l inc -o ${TMPDIR}/transient -C  ${TMPDIR}/transient_checkpoints
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [[ "${output}" =~  "Redefine missing checkpoint" ]]
}
@test "Backup: create full backup" {
    [ -z $INCTEST ] && skip "skipping"
    run ../virtnbdbackup -d $VM -l full -o ${TMPDIR}/inctest
    echo "output = ${output}"
    [[ "${output}" =~  "Saved qcow image config" ]]
    [ "$status" -eq 0 ]
    [ -e "${TMPDIR}/inctest/sda.virtnbdbackup.0.qcow.json" ]
    [ -e "${TMPDIR}/inctest/sda.full.data" ]
}
@test "Backup: incremental and differential backup must fail if partial file found" {
    [ -z $INCTEST ] && skip "skipping"
    touch ${TMPDIR}/inctest/sda.partial

    run ../virtnbdbackup -d $VM -l inc -o ${TMPDIR}/inctest
    echo "output = ${output}"
    [ "$status" -eq 1 ]

    run ../virtnbdbackup -d $VM -l diff -o ${TMPDIR}/inctest
    echo "output = ${output}"
    [ "$status" -eq 1 ]

    rm -f ${TMPDIR}/inctest/sda.partial
}
@test "Incremental Setup: destroy VM" {
    [ -z $INCTEST ] && skip "skipping"
    run virsh destroy $VM
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Incremental Setup: mount disk via guestmount and create file" {
    [ -z $INCTEST ] && skip "skipping"
    mkdir -p /empty
    run guestmount -d $VM -m /dev/sda1  /empty/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    echo incfile > /empty/incfile
    run umount /empty/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Incremental Setup: start VM after creating file" {
    [ -z $INCTEST ] && skip "skipping"
    sleep 5 # not sure why..
    run virsh start $VM
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Incremental Backup: create first incremental backup" {
    [ -z $INCTEST ] && skip "skipping"
    run ../virtnbdbackup -d $VM -l inc -o ${TMPDIR}/inctest
    echo "output = ${output}"
    [[ "${output}" =~  "Saved qcow image config" ]]
    [ -e "${TMPDIR}/inctest/sda.virtnbdbackup.1.qcow.json" ]
    [ "$status" -eq 0 ]
    if [ ! -z ${VM_TPM} ]; then
        [ -e "${TMPDIR}/inctest/swtpm-tpm2-00.permall.virtnbdbackup.0" ]
        [ -e "${TMPDIR}/inctest/swtpm-tpm2-00.permall.virtnbdbackup.1" ]
    fi
}
@test "Incremental Backup: create second incremental backup" {
    [ -z $INCTEST ] && skip "skipping"
    run ../virtnbdbackup -d $VM -l inc -o ${TMPDIR}/inctest
    echo "output = ${output}"
    [ -e "${TMPDIR}/inctest/sda.virtnbdbackup.2.qcow.json" ]
    [ "$status" -eq 0 ]
}
@test "Incremental Restore: restore data and check if file from incremental backup exists" {
    [ -z $INCTEST ] && skip "skipping"
    rm -rf ${TMPDIR}/RESTOREINC/
    run ../virtnbdrestore  -i ${TMPDIR}/inctest/ -o ${TMPDIR}/RESTOREINC/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    FILENAME=$(basename ${VM_IMAGE})
    run guestmount -a ${TMPDIR}/RESTOREINC/${FILENAME} -m /dev/sda1  /empty
    [ "$status" -eq 0 ]
    echo "output = ${output}"
    [ -e /empty/incfile ]
    run umount /empty
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Incremental Restore: restore data until first incremental backup" {
    [ -z $INCTEST ] && skip "skipping"
    rm -rf ${TMPDIR}/RESTOREINC/
    run ../virtnbdrestore -i ${TMPDIR}/inctest/ --until virtnbdbackup.1 -o ${TMPDIR}/RESTOREINC/
    echo "output = ${output}"
    [[ "${output}" =~  "Reached checkpoint [virtnbdbackup.1]" ]]
    echo "output = ${output}"
    [[ ! "${output}" =~  "Applying data from backup file.*virtnbdbackup.2.*" ]]
}
@test "Incremental Restore: restore with --sequence option" {
    [ -z $INCTEST ] && skip "skipping"
    rm -rf ${TMPDIR}/RESTOREINC/
    run ../virtnbdrestore  -i ${TMPDIR}/inctest/ --sequence sda.full.data,sda.inc.virtnbdbackup.1.data -o ${TMPDIR}/SEQUENCE
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [ -e ${TMPDIR}/SEQUENCE/sda ]
}


# tests for offline incremental backup

@test "Incremental Setup: destroy VM for offline backup" {
    [ -z $INCTEST ] && skip "skipping"
    run virsh destroy $VM
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Incremental Setup: mount offline disk via guestmount and create file" {
    [ -z $INCTEST ] && skip "skipping"
    mkdir -p /empty
    run guestmount -d $VM -m /dev/sda1  /empty/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    echo incfile-offline > /empty/incfile-offline
    run umount /empty/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Wait for things to settle {
    [ -z $GITHUB_JOB ] && skip "on homelab"
    sleep 5
}
@test "Offline Backup: full backup must be switched to copy" {
    [ -z $INCTEST ] && skip "skipping"
    run ../virtnbdbackup -d $VM -l full -o ${TMPDIR}/offline-full
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [[ "${output}" =~  "Domain is offline, resetting backup options" ]]
    [ -e "${TMPDIR}/offline-full/sda.copy.data" ]
    if [ ! -z ${VM_TPM} ]; then
        cmp "$(tpmState $VM)" "${TMPDIR}/offline-full/swtpm-tpm2-00.permall.copy"
    fi
}
@test "Offline Backup: incremental backup for offline VM" {
    [ -z $INCTEST ] && skip "skipping"
    run virsh destroy $VM
    run ../virtnbdbackup -d $VM -l inc -o ${TMPDIR}/inctest
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Restore: restore data and check if file from offline incremental backup exists" {
    [ -z $INCTEST ] && skip "skipping"
    rm -rf ${TMPDIR}/RESTOREINC/
    run ../virtnbdrestore -i ${TMPDIR}/inctest/ -o ${TMPDIR}/RESTOREINC/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    FILENAME=$(basename ${VM_IMAGE})
    run guestmount -a ${TMPDIR}/RESTOREINC/${FILENAME} -m /dev/sda1  /empty
    [ "$status" -eq 0 ]
    echo "output = ${output}"
    [ -e /empty/incfile ]
    [ -e /empty/incfile-offline ]
    run umount /empty
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    run virsh start $VM
}
@test "Restore: compression option must be refused if incremental backups would be applied" {
    [ -z $INCTEST ] && skip "skipping"
    rm -rf ${TMPDIR}/RESTORECOMPRESSED
    run ../virtnbdrestore --compress -i ${TMPDIR}/inctest/ -o ${TMPDIR}/RESTORECOMPRESSED/
    echo "output = ${output}"
    [ "$status" -eq 1 ]
    [[ "${output}" =~ "Option --compress can only be used to restore a single full or copy backup" ]]
    FILENAME=$(basename ${VM_IMAGE})
    [ ! -e ${TMPDIR}/RESTORECOMPRESSED/${FILENAME} ]
}
@test "Restore: compression option must be refused with sequence of multiple files" {
    [ -z $INCTEST ] && skip "skipping"
    rm -rf ${TMPDIR}/SEQUENCECOMPRESSED
    run ../virtnbdrestore --compress -i ${TMPDIR}/inctest/ --sequence sda.full.data,sda.inc.virtnbdbackup.1.data -o ${TMPDIR}/SEQUENCECOMPRESSED
    echo "output = ${output}"
    [ "$status" -eq 1 ]
    [[ "${output}" =~ "Option --compress can only be used to restore a single full or copy backup" ]]
    [ ! -e ${TMPDIR}/SEQUENCECOMPRESSED/sda ]
}
@test "Restore: restore full backup using compression option and compare with uncompressed restore" {
    [ -z $INCTEST ] && skip "skipping"
    rm -rf ${TMPDIR}/RESTORECOMPRESSED ${TMPDIR}/RESTOREFULL
    run ../virtnbdrestore --compress --until virtnbdbackup.0 -i ${TMPDIR}/inctest/ -o ${TMPDIR}/RESTORECOMPRESSED/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    run ../virtnbdrestore --until virtnbdbackup.0 -i ${TMPDIR}/inctest/ -o ${TMPDIR}/RESTOREFULL/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    FILENAME=$(basename ${VM_IMAGE})
    run qemu-img compare ${TMPDIR}/RESTORECOMPRESSED/${FILENAME} ${TMPDIR}/RESTOREFULL/${FILENAME}
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Offline Backup: full backup with vm startup option" {
    run virsh destroy $VM
    run ../virtnbdbackup -d $VM -l full -o ${TMPDIR}/offline-full-option -S
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [[ "${output}" =~  "Starting domain in paused state" ]]
    run virsh start $VM
    [ "$status" -eq 0 ]
}

@test "Restore: restore vm and adjust vm config" {
    [ -z $INCTEST ] && skip "skipping"
    rm -rf ${TMPDIR}/RESTORECONFIG/
    run ../virtnbdrestore -c -i ${TMPDIR}/inctest/ -o ${TMPDIR}/RESTORECONFIG/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    run virsh define ${TMPDIR}/RESTORECONFIG/vmconfig*.xml
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    run virsh undefine restore_$VM --keep-nvram --checkpoints-metadata
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Restore: restore vm, adjust vm config, register VM" {
    [ -z $INCTEST ] && skip "skipping"
    rm -rf ${TMPDIR}/RESTORECONFIG/
    run ../virtnbdrestore -Dc --name restoretest -i ${TMPDIR}/inctest/ -o ${TMPDIR}/RESTORECONFIG/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    run virsh undefine restoretest --keep-nvram
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Restore: --network must remap and --network-remove must remove interfaces" {
    [ -z $INCTEST ] && skip "skipping"
    rm -rf ${TMPDIR}/NETBACKUP/ ${TMPDIR}/RESTORENET/
    cp -r ${TMPDIR}/inctest/ ${TMPDIR}/NETBACKUP/
    # test vms have no interfaces: add some to the saved configs
    sed -i "s|</devices>|<interface type='bridge'><source bridge='br-vnbdkeep'/><model type='virtio'/></interface><interface type='bridge'><source bridge='br-vnbdgone'/></interface></devices>|" ${TMPDIR}/NETBACKUP/vmconfig*.xml
    run ../virtnbdrestore -c --network br-vnbdkeep:network=vnbdnet --network-remove br-vnbdgone -i ${TMPDIR}/NETBACKUP/ -o ${TMPDIR}/RESTORENET/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    run cat ${TMPDIR}/RESTORENET/vmconfig*.xml
    echo "output = ${output}"
    [[ "${output}" =~ "<interface type=\"network\">" ]]
    [[ "${output}" =~ "<source network=\"vnbdnet\"/>" ]]
    [[ ! "${output}" =~ "br-vnbd" ]]
}
@test "Restore: --network with unknown network must fail before restoring data" {
    [ -z $INCTEST ] && skip "skipping"
    rm -rf ${TMPDIR}/RESTORENET/
    run ../virtnbdrestore -c --network br-doesnotexist:br0 -i ${TMPDIR}/NETBACKUP/ -o ${TMPDIR}/RESTORENET/
    echo "output = ${output}"
    [ "$status" -ne 0 ]
    [[ "${output}" =~ "No interface attached to network: br-doesnotexist" ]]
    [ ! -e ${TMPDIR}/RESTORENET/$(basename ${VM_IMAGE}) ]
    rm -rf ${TMPDIR}/NETBACKUP/ ${TMPDIR}/RESTORENET/
}
@test "Restore: option --start without -D must fail" {
    rm -rf ${TMPDIR}/RESTORESTART/
    run ../virtnbdrestore --start -i ${TMPDIR}/inctest/ -o ${TMPDIR}/RESTORESTART/
    echo "output = ${output}"
    [ "$status" -ne 0 ]
    [[ "${output}" =~ "--start requires option -D" ]]
    [ ! -e ${TMPDIR}/RESTORESTART/ ]
}
@test "Restore: restore vm, register and start VM" {
    [ -z $INCTEST ] && skip "skipping"
    rm -rf ${TMPDIR}/RESTORESTART/
    run ../virtnbdrestore -D --start --name restorestart -i ${TMPDIR}/inctest/ -o ${TMPDIR}/RESTORESTART/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [[ "${output}" =~ "Started domain [restorestart]" ]]
    run virsh domstate restorestart
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [[ "${output}" =~ "running" ]]
    run virsh destroy restorestart
    run virsh undefine restorestart --keep-nvram
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}


# differential backup

@test "Differential Setup: Prepare test for differential backup" {
    [ -z $INCTEST ] && skip "skipping"
    command -v guestmount || exit 1
    rm -rf ${TMPDIR}/difftest
}
@test "Differential Backup: differential backup must fail without any checkpoints" {
    [ -z $INCTEST ] && skip "skipping"
    run ../virtnbdbackup -d $VM -l diff -o ${TMPDIR}/difftest
    echo "output = ${output}"
    [ "$status" -eq 1 ]
    rm -rf ${TMPDIR}/difftest
}
@test "Differential Backup: create full backup" {
    [ -z $INCTEST ] && skip "skipping"
    run ../virtnbdbackup -d $VM -l full -o ${TMPDIR}/difftest
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Differential Setup: destroy VM" {
    [ -z $INCTEST ] && skip "skipping"
    run virsh destroy $VM
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Differential Setup: mount disk via guestmount and create file" {
    [ -z $INCTEST ] && skip "skipping"
    mkdir -p /empty
    run guestmount -d $VM -m /dev/sda1  /empty/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    echo difffile1 > /empty/diffile1
    run umount /empty/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Differential Setup: start VM after creating file" {
    [ -z $INCTEST ] && skip "skipping"
    sleep 5 # not sure why..
    run virsh start $VM
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Differential Backup: create first differential backup" {
    [ -z $INCTEST ] && skip "skipping"
    run ../virtnbdbackup -d $VM -l inc -o ${TMPDIR}/difftest
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Differential Setup: destroy VM again" {
    [ -z $INCTEST ] && skip "skipping"
    run virsh destroy $VM
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Differential Setup: mount disk via guestmount and create second file" {
    [ -z $INCTEST ] && skip "skipping"
    mkdir -p /empty
    run guestmount -d $VM -m /dev/sda1  /empty/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    echo difffile2 > /empty/diffile2
    run umount /empty/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Differential Setup: start VM after creating second file" {
    [ -z $INCTEST ] && skip "skipping"
    sleep 5 # not sure why..
    run virsh start $VM
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Differential Backup: create second differential backup" {
    [ -z $INCTEST ] && skip "skipping"
    run ../virtnbdbackup -d $VM -l inc -o ${TMPDIR}/difftest
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Differential Restore: restore data and check if both files from differential backup exists" {
    [ -z $INCTEST ] && skip "skipping"
    rm -rf ${TMPDIR}/RESTOREINC/
    run ../virtnbdrestore -i ${TMPDIR}/difftest/ -o ${TMPDIR}/RESTOREDIFF/
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    FILENAME=$(basename ${VM_IMAGE})
    run guestmount -a ${TMPDIR}/RESTOREDIFF/${FILENAME} -m /dev/sda1  /empty
    [ "$status" -eq 0 ]
    echo "output = ${output}"
    [ -e /empty/diffile1 ]
    [ -e /empty/diffile2 ]
    run umount /empty
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Backup: create backup in auto mode to empty directory: full backup must be executed" {
    [ -z $INCTEST ] && skip "skipping"
    run ../virtnbdbackup -d $VM -l auto -o ${TMPDIR}/autotest $OPT
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [[ "${output}" =~  "Backup mode auto, target folder is empty: executing full backup" ]]
    [[ "${output}" =~  "" ]]
    run ls ${TMPDIR}/autotest/*full.data
    [ "$status" -eq 0 ]
}
@test "Backup: create backup in auto mode to existing directory: incremental backup must be executed" {
    [ -z $INCTEST ] && skip "skipping"
    run ../virtnbdbackup -d $VM -l auto -o ${TMPDIR}/autotest $OPT
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    [[ "${output}" =~  "Backup mode auto: executing incremental backup" ]]
    run ls ${TMPDIR}/autotest/*inc*.data
    [ "$status" -eq 0 ]
}
@test "Backup: create backup in auto mode to existing directory with missing full backup must fail" {
    [ -z $INCTEST ] && skip "skipping"
    mkdir -p ${TMPDIR}/autotestfail
    touch ${TMPDIR}/autotestfail/sda.copy.data
    run ../virtnbdbackup -d $VM -l auto -o ${TMPDIR}/autotestfail
    echo "output = ${output}"
    [ "$status" -eq 1 ]
}
@test "Backup: test remote backup functionality via localhost" {
    run ../virtnbdbackup -U qemu+ssh://root@localhost/system --ssh-user root -d $VM -v -o  ${TMPDIR}/remotebackup
    echo "output = ${output}"
    [[ "${output}" =~  "Connecting remote system" ]]
    [ "$status" -eq 0 ]
    if [ ! -z ${VM_UEFI_VARS} ]; then
        [ -e "${TMPDIR}/remotebackup/UEFI.fd" ]
        [ -e "${TMPDIR}/remotebackup/UEFI_VARS.fd" ]
    fi
    if [ ! -z ${VM_TPM} ]; then
        cmp "$(tpmState $VM)" "${TMPDIR}/remotebackup/swtpm-tpm2-00.permall.copy"
    fi
}
@test "Backup: test remote backup functionality via localhost to zip file" {
    run ../virtnbdbackup -U qemu+ssh://root@localhost/system --ssh-user root -d $VM -o - >  ${TMPDIR}/remotebackup.zip
    echo "output = ${output}"
    [[ "${output}" =~  "Connecting remote system" ]]
    [ "$status" -eq 0 ]
}
@test "Backup: test remote backup functionality: backup offline vm " {
    run virsh destroy $VM
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    run ../virtnbdbackup -U qemu+ssh://root@localhost/system --ssh-user root -d $VM -o ${TMPDIR}/remotebackup-offline
    echo "output = ${output}"
    [[ "${output}" =~  "Connecting remote system" ]]
    [ "$status" -eq 0 ]
    run virsh start $VM
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Restore: test remote restore functionality via localhost" {
    run ../virtnbdrestore -U qemu+ssh://root@localhost/system --ssh-user root -v -i  ${TMPDIR}/remotebackup -o ${TMPDIR}/remoterestore --logfile ${TMPDIR}/remoterestore.log
    echo "output = ${output}"
    [[ "${output}" =~  "Connecting remote system" ]]
    [ "$status" -eq 0 ]
}
@test "TPM: remote restore and define vm must restore TPM state" {
    [ -z $VM_TPM ] && skip "skipping"
    rm -rf ${TMPDIR}/remoterestore-tpm
    run ../virtnbdrestore -U qemu+ssh://root@localhost/system --ssh-user root -Dc --name restoretpm -i ${TMPDIR}/remotebackup -o ${TMPDIR}/remoterestore-tpm
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    cmp "${TMPDIR}/remotebackup/swtpm-tpm2-00.permall.copy" "$(tpmState restoretpm)"
    run virsh undefine restoretpm --keep-nvram --tpm
    echo "output = ${output}"
    [ "$status" -eq 0 ]
}
@test "Restore: test remote restore functionality with compress option via localhost" {
    run ../virtnbdrestore -U qemu+ssh://root@localhost/system --compress --ssh-user root -v -i  ${TMPDIR}/remotebackup -o ${TMPDIR}/remoterestore_compressed --logfile ${TMPDIR}/remoterestore_compressed.log
    echo "output = ${output}"
    [[ "${output}" =~  "Connecting remote system" ]]
    [ "$status" -eq 0 ]
}
@test "Backup: test estimating backup size" {
    run ../virtnbdbackup -d $VM -l full -o ${TMPDIR}/estimation
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    run ../virtnbdbackup -d $VM -l inc -o ${TMPDIR}/estimation -p
    echo "output = ${output}"
    [[ "${output}" =~  "Estimated checkpoint backup size" ]]
    [ "$status" -eq 0 ]
}
@test "Map: Map full backup to nbd block device, check device size and partitions, mount filesystem" {
    [ -f /.dockerenv ] && skip "won't work inside docker image"
    [ -z $MAPTEST ] && skip "skipping"
    [ ! -z $GITHUB_JOB ] && skip "on github ci"
    modprobe nbd max_partitions=1 || true
    ../virtnbdmap -f ${TMPDIR}/inctest/sda.full.data,${TMPDIR}/inctest/sda.inc.virtnbdbackup.1.data 3>- &
    PID=$!
    sleep 10
    echo $PID >&3
    run fdisk -l /dev/nbd0
    echo "output = ${output}"
    [[ "${output}" =~  "Disk /dev/nbd0: 50 MiB, 52428800 bytes, 102400 sectors" ]]
    [[ "${output}" =~  "nbd0p1" ]]

    mkdir -p /empty
    run mount /dev/nbd0p1 /empty
    echo "output = ${output}"
    [ "$status" -eq 0 ]

    run ls -1 /empty/incfile
    echo "output = ${output}"
    [ "$status" -eq 0 ]

    run umount /empty
    kill -2 $PID
}

@test "Map: Map full backup with automatically detected incrementals, mount filesystem" {
    [ -f /.dockerenv ] && skip "won't work inside docker image"
    [ -z $MAPTEST ] && skip "skipping"
    [ ! -z $GITHUB_JOB ] && skip "on github ci"
    modprobe nbd max_partitions=1 || true
    ../virtnbdmap -f ${TMPDIR}/inctest/sda.full.data -a -L ${TMPDIR}/map-auto.log 3>- &
    PID=$!
    sleep 10
    echo $PID >&3
    run grep -E "Detected \[[1-9][0-9]*\] incremental or differential backups" ${TMPDIR}/map-auto.log
    echo "output = ${output}"
    [ "$status" -eq 0 ]

    mkdir -p /empty
    run mount /dev/nbd0p1 /empty
    echo "output = ${output}"
    [ "$status" -eq 0 ]

    run ls -1 /empty/incfile
    echo "output = ${output}"
    [ "$status" -eq 0 ]

    run umount /empty
    kill -2 $PID
}

@test "Map: Map automatically detected sequence until checkpoint" {
    [ -f /.dockerenv ] && skip "won't work inside docker image"
    [ -z $MAPTEST ] && skip "skipping"
    [ ! -z $GITHUB_JOB ] && skip "on github ci"
    modprobe nbd max_partitions=1 || true
    ../virtnbdmap -f ${TMPDIR}/inctest/ -a --until virtnbdbackup.1 -L ${TMPDIR}/map-until.log 3>- &
    PID=$!
    sleep 10
    echo $PID >&3
    run grep "Stopping sequence at .*sda.inc.virtnbdbackup.1.data" ${TMPDIR}/map-until.log
    echo "output = ${output}"
    [ "$status" -eq 0 ]
    run grep "sda.inc.virtnbdbackup.2.data" ${TMPDIR}/map-until.log
    [ "$status" -eq 1 ]

    run fdisk -l /dev/nbd0
    echo "output = ${output}"
    [[ "${output}" =~  "nbd0p1" ]]
    kill -2 $PID
}

@test "Check for leftover qemu-nbd processes" {
    run pgrep qemu-nbd
    echo "output = ${output}"
    [ "$status" -eq 1 ]
}
