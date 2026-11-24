#!/usr/bin/env bash
set -euo pipefail

# LINKTICKET WEB - Nginx installation
# Amazon Linux 2023

if [[ "$(id -u)" -ne 0 ]]; then
    echo "ERROR: Run as root."
    exit 1
fi

echo "[1/3] Installing Nginx"
dnf install -y nginx

echo "[2/3] Enabling Nginx"
systemctl enable nginx

echo "[3/3] Checking installation"
nginx -v

echo "Nginx installation completed."