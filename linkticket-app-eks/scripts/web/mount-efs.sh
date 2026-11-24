#!/usr/bin/env bash
set -euo pipefail

# LINKTICKET WEB EFS mount
# Amazon Linux 2023

EFS_ID="fs-0de5074069e0c7a8c"
ACCESS_POINT="fsap-0f6a860eae4a421ab"
MOUNT_DIR="/nfs-storage"

if [[ "$(id -u)" -ne 0 ]]; then
    echo "ERROR: Run as root."
    exit 1
fi

echo "[1/4] Installing EFS utilities"
dnf install -y amazon-efs-utils

echo "[2/4] Creating mount directory"
mkdir -p "$MOUNT_DIR"

echo "[3/4] Configuring persistent mount"

FSTAB_ENTRY="${EFS_ID}:/ ${MOUNT_DIR} efs _netdev,noresvport,tls,accesspoint=${ACCESS_POINT},nofail 0 0"

if ! grep -Fq "${EFS_ID}:/ ${MOUNT_DIR} efs " /etc/fstab; then
    echo "$FSTAB_ENTRY" >> /etc/fstab
fi

echo "[4/4] Mounting EFS"

if ! mountpoint -q "$MOUNT_DIR"; then
    mount "$MOUNT_DIR"
fi

findmnt -T "$MOUNT_DIR"

echo "EFS mount completed."