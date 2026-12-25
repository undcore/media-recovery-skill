#!/bin/bash
# Runs only in the ephemeral Debian CI container. Build a minimal, networkless guest.
set -euo pipefail
test -f /.dockerenv
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends busybox-static kmod cpio python3 qemu-system-x86 e2fsprogs gddrescue
work=$(mktemp -d /tmp/recovery-lab.XXXXXXXX)
trap 'rm -rf -- "${work:?}"' EXIT
root=$work/root
pkg=$(apt-cache depends linux-image-amd64 | awk '/Depends: linux-image-[0-9]/ { print $2; exit }')
(cd "$work" && apt-get download "$pkg" && dpkg-deb --extract ./*.deb guest-kernel)
kernel=$(ls "$work"/guest-kernel/boot/vmlinuz-*amd64 | sort -V | tail -1)
version=${kernel##*/vmlinuz-}
mkdir -p "$root"/{dev,proc,sys,bin,lib,usr/bin,usr/lib,out,tmp,lab}
cp /bin/busybox "$root/bin/busybox"
ln -s busybox "$root/bin/sh"
cp -L /usr/bin/python3 /usr/bin/ddrescue "$root/usr/bin/"
cp -a /usr/lib/python3.11 "$root/usr/lib/"
for lib in $(ldd /usr/bin/ddrescue /usr/bin/python3 /usr/lib/python3.11/lib-dynload/*.so 2>/dev/null | awk '$3 ~ /^\// {print $3} $1 ~ /^\// && $1 !~ /:$/ {print $1}' | sort -u); do
  cp -L --parents "$lib" "$root"
done
# Copy only the guest drivers and their dependencies. No modules are loaded on the host.
depmod -b "$work/guest-kernel" "$version"
for mod in virtio_blk virtio_pci ext4 sd_mod ahci xhci_pci uas usb_storage vfat nls_cp437 nls_ascii; do
  modprobe --show-depends --dirname "$work/guest-kernel" --set-version "$version" "$mod" | awk '/^insmod /{print $2}'
done | sed "s|^$work/guest-kernel||" | awk '!seen[$0]++' > "$root/drivers"
(cd "$work/guest-kernel" && while read -r module; do cp --parents ".$module" "$root"; done < "$root/drivers")
cp .agents/skills/media-recovery/scripts/{device,rescue,triage,adaptive}.py "$root/lab/"
cp tools/vm/guest.py "$root/lab/"
cp tools/vm/init "$root/init"
chmod +x "$root/init"
(cd "$root" && find . -print0 | cpio --null -o --format=newc --quiet | gzip -1) > "$work/root.gz"
python3 -B tools/vm/host.py "$kernel" "$work"
