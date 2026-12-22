#!/bin/bash
# Runs only in the ephemeral Debian CI container. Build a minimal, networkless guest.
set -euo pipefail
test -f /.dockerenv
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends linux-image-amd64 busybox-static kmod cpio python3 qemu-system-x86 e2fsprogs
work=$(mktemp -d)
root=$work/root
kernel=$(ls /boot/vmlinuz-*amd64 | sort -V | tail -1)
version=${kernel#/boot/vmlinuz-}
mkdir -p "$root"/{dev,proc,sys,bin,lib,usr/bin,usr/lib,out,tmp,lab}
cp /bin/busybox "$root/bin/busybox"
ln -s busybox "$root/bin/sh"
cp -L /usr/bin/python3 "$root/usr/bin/python3"
cp -a /usr/lib/python3.11 "$root/usr/lib/"
for lib in $(ldd /usr/bin/python3 /usr/lib/python3.11/lib-dynload/*.so 2>/dev/null | awk '$3 ~ /^\// {print $3} $1 ~ /^\// {print $1}' | sort -u); do
  cp -L --parents "$lib" "$root"
done
# Copy only the guest drivers and their dependencies. No modules are loaded on the host.
for mod in virtio_blk virtio_pci ext4 sd_mod ahci xhci_pci usb_storage; do
  modprobe --show-depends --set-version "$version" "$mod" | awk '/^insmod /{print $2}'
done | awk '!seen[$0]++' > "$root/drivers"
while read -r module; do cp --parents "$module" "$root"; done < "$root/drivers"
cp .agents/skills/media-recovery/scripts/{device,rescue,triage}.py "$root/lab/"
cp tools/vm/guest.py "$root/lab/"
cp tools/vm/init "$root/init"
chmod +x "$root/init"
(cd "$root" && find . -print0 | cpio --null -o --format=newc --quiet | gzip -1) > "$work/root.gz"
python3 -B tools/vm/host.py "$kernel" "$work"
