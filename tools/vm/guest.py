"""Runs inside the disposable QEMU guest only. Never run this on a host."""
from pathlib import Path
import errno
import fcntl
import os
import subprocess
import time

import device

assert Path("/sys/class/dmi/id/product_name").read_text().strip() == "MediaRecoveryLab"
assert os.getpid() != 1 and Path("/drivers").exists()
root = Path("/out")
assert os.path.ismount(root)


def wait_for(condition):
    for _ in range(150):
        if condition():
            return
        time.sleep(.2)
    raise AssertionError("virtual device transition timed out")


def nodes(usb):
    return [p for p in Path("/sys/block").glob("sd*") if ("/usb" in str(p.resolve())) == usb]


def name(p):
    return Path("/dev") / p.name


def reject(fn, reason):
    try:
        fn()
    except device.Stop as exc:
        assert str(exc) == reason, (reason, exc)
        print("PASS: refused", reason)
        return
    raise AssertionError("unexpected acceptance: " + reason)


def protect(node):
    # This ioctl is a test fixture operation only, restricted to synthetic 16 MiB guest disks.
    assert node in nodes(True)+nodes(False) and device.get(node, "size") == "32768"
    if device.get(node, "ro") == "0":
        with name(node).open("rb") as fd:
            fcntl.ioctl(fd, 0x125d, (1).to_bytes(4, "little"))
    assert device.get(node, "ro") == "1"


def drive(node, job):
    print("fixture", node.name, device.get(node, "device/model"),
          sorted(n.name for n in (node / "device").iterdir() if n.name in ("wwid", "vpd_pg80")))
    return device.Disk(name(node), root / job)


wait_for(lambda: len(nodes(False)) == len(nodes(True)) == 1)
ata, stick = nodes(False)[0], nodes(True)[0]
reject(lambda: drive(ata, "ata"), "source_not_read_only")
protect(ata)
protect(stick)
mount = Path("/tmp/source")
mount.mkdir()
subprocess.run(["mount", "-t", "vfat", "-o", "ro,iocharset=ascii", str(name(ata)), str(mount)], check=True)
reject(lambda: drive(ata, "mounted"), "mounted_source")
reject(lambda: device.Disk(name(ata), mount / "bad"), "same_disk")
subprocess.run(["umount", str(mount)], check=True)
hd = drive(ata, "ata")
reject(lambda: device.execute(hd, "wrong", True), "review_required")
reject(lambda: device.execute(hd, hd.token, False), "review_required")
a = device.execute(hd, hd.token, True, pause_after=4)
assert a["status"] == "paused" and a["finished_bytes"] == 4*device.MIB, a
a = device.execute(hd, hd.token, True, resume=True)
assert a["status"] == "finished" and a["finished_bytes"] == 16*device.MIB, a
truth = (root / "ata/recovered.img").read_bytes()
print("LAB_SATA_SHA256", device.digest(truth))
print("PASS: SATA pause and resume", a)
usb = drive(stick, "usb")
reject(lambda: device.execute(drive(stick, "ata"), drive(stick, "ata").token, True, resume=True),
       "job_mismatch")
reads = 0


def unplug():
    global reads
    reads += 1
    if reads == 3:
        print("LAB_UNPLUG")
        wait_for(lambda: not nodes(True))
    return False


result = device.execute(usb, usb.token, True, stopped=unplug)
assert result["status"] in ("disconnected", "device_changed"), result
assert result["finished_bytes"] == 2*device.MIB, result
print("PASS: hot unplug", result)
print("LAB_REPLUG")
wait_for(lambda: len(nodes(True)) == 1 and name(nodes(True)[0]).exists())
time.sleep(1)
replacement = nodes(True)[0]
protect(replacement)
again = drive(replacement, "usb")
assert again.geometry[0] != usb.geometry[0]
assert again.token == usb.token
result = device.execute(again, again.token, True, resume=True)
print("First sweep", result)
assert result["status"] == "partial" and result["errors"] > 0, result
print("PASS: explicit USB resume after replug", result)
final = device.execute(again, again.token, True, resume=True, refine=True)
print("USB error isolation", final)
assert final["status"] == "partial" and final["finished_bytes"] == len(truth)-512, final
image = (root / "usb/recovered.img").read_bytes()
pos = 8192*512
assert image[:pos] == truth[:pos] and image[pos+512:] == truth[pos+512:]
assert image[pos:pos+512] == bytes(512) and truth[pos:pos+512] != bytes(512)
# Independent sector reads on the same read-only USB guest device. No test-mode mask.
import adaptive
import io
photo = root/"photo.img"
table = root/"photo.map"
assert again.size==len(truth) and again.unit==512 and again.bus=="usb"
assert device.get(replacement,"ro")=="1"
length = 25*512
subprocess.run(["/usr/bin/ddrescue","-d","-q","-c1","-i",str(pos),"-o0","-s",str(length),
                str(name(replacement)),str(photo),str(table)],check=True,timeout=60)
expected = bytes(512)+truth[pos+512:pos+length]
assert photo.read_bytes()==expected
parts = [(0,pos,"!?","-"),(pos,length,"?","-"),(pos+length,len(truth)-pos-length,"!?","-")]
memory = io.BytesIO(bytes(len(truth)))
def save_parts(rows,reason):
    parts[:] = rows
with again.connect():
    for refine in (False,True):
        adaptive.copy(again,memory,parts,save_parts,lambda:1<<30,lambda:False,
                      refine=refine,groups=[(length,[(pos,pos+length)])])
assert memory.getvalue()[pos:pos+length]==expected
assert [(p,n) for p,n,state,_ in parts if state=="-"]==[(pos,512)]
print("LAB_GUIDED virtual USB: GNU and adaptive agree on 24 readable sectors and 1 bad sector")
for node in (ata, replacement):
    assert int(device.get(node, "stat").split()[6]) == 0
print("PASS: exactly one bad sector, no source sectors written")
print("LAB_SUCCESS")
