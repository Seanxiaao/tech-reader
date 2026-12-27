#!/bin/bash
# Tries format_if_empty from server-setup.sh on real (loop) disks. Needs root on Linux; CI runs it.
set -euo pipefail
cd "$(dirname "$0")"
eval "$(sed -n '/^format_if_empty()/,/^}/p' server-setup.sh)"
work=$(mktemp -d)
new_disk() { truncate -s 64M "$work/$1"; losetup --find --show "$work/$1"; }

disk=$(new_disk noise) # like a new encrypted disk: not zeros, but nothing on it either
dd if=/dev/urandom of="$disk" bs=1M count=8 status=none
format_if_empty "$disk"
mkdir "$work/mnt" && mount "$disk" "$work/mnt" && echo library > "$work/mnt/reader.db" && umount "$work/mnt"

format_if_empty "$disk" # a second time, as after replacing the server: keeps the library
mount "$disk" "$work/mnt" && grep -q library "$work/mnt/reader.db" && umount "$work/mnt"

other=$(new_disk other) && mkfs.ext4 -q -L something-else "$other"
if (format_if_empty "$other") 2>/dev/null; then echo "Accepted a foreign disk" >&2; exit 1; fi
[ "$(blkid -p -s LABEL -o value "$other")" = something-else ]
if (format_if_empty /dev/does-not-exist) 2>/dev/null; then echo "Accepted a missing disk" >&2; exit 1; fi
losetup -d "$disk" "$other"
echo "Data disk: formats only an empty one."
