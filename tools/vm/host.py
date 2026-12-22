"""QEMU TCG tests, using only disposable regular files from the CI workspace."""
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from recovery_lab import make_volume

kernel, folder = sys.argv[1], Path(sys.argv[2])
source = folder / "synthetic.img"
truth, _ = make_volume(source)
target = folder / "target.img"
with target.open("xb") as f:
    f.truncate(384*1024**2)
subprocess.run(["mkfs.ext4", "-q", "-F", str(target)], check=True)
sock = str(folder / "control")
config = folder / "fault.conf"
config.write_text('[inject-error]\nevent = "read_aio"\nerrno = "5"\nsector = "8192"\n')
usb = dict(driver="usb-uas", bus="xhci.0", id="flash")
lun = {"driver": "scsi-hd", "bus": "flash.0", "scsi-id": 0, "lun": 0,
       "drive": "stick", "serial": "LAB-USB-987654", "wwn": 0x5000123412345678}
args = [
    "qemu-system-x86_64", "-machine", "q35,accel=tcg", "-m", "768M", "-smp", "2",
    "-nic", "none", "-no-reboot", "-display", "none", "-serial", "stdio", "-monitor", "none",
    "-smbios", "type=1,product=MediaRecoveryLab",
    "-qmp", f"unix:{sock},server=on,wait=off",
    "-kernel", kernel, "-initrd", str(folder / "root.gz"),
    "-append", "console=ttyS0 panic=1 loglevel=4 random.trust_cpu=on",
    "-drive", f"file={target},format=raw,if=virtio",
    "-drive", f"file={source},format=raw,snapshot=on,if=none,id=hdd",
    "-device", "ide-hd,drive=hdd,bus=ide.0,serial=LAB-SATA-12345",
    "-device", "qemu-xhci,id=xhci",
    "-blockdev", f"driver=file,filename={source},read-only=on,node-name=back",
    "-blockdev", f"driver=blkdebug,image=back,config={config},read-only=on,node-name=filter",
    "-blockdev", "driver=raw,file=filter,read-only=on,node-name=stick",
    "-device", json.dumps(usb), "-device", json.dumps(lun),
]


def qmp(stream, command, params=None):
    stream.write(json.dumps({"execute": command, "arguments": params or {}}).encode()+b"\n")
    while True:
        msg = json.loads(stream.readline())
        if "error" in msg:
            raise RuntimeError(msg["error"])
        if "return" in msg:
            return


vm = subprocess.Popen(args, cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                      text=True, errors="replace")
success = False
correct_sata = False
try:
    with socket.socket(socket.AF_UNIX) as client:
        for _ in range(100):
            if Path(sock).exists() or vm.poll() is not None:
                break
            time.sleep(.1)
        if vm.poll() is not None:
            raise RuntimeError(vm.stdout.read())
        client.settimeout(15)
        client.connect(sock)
        control = client.makefile("rwb", buffering=0)
        assert "QMP" in json.loads(control.readline())
        qmp(control, "qmp_capabilities")
        for line in vm.stdout:
            print(line.rstrip(), flush=True)
            if "LAB_UNPLUG" in line:
                qmp(control, "device_del", {"id": "flash"})
            if "LAB_REPLUG" in line:
                qmp(control, "device_add", usb)
                qmp(control, "device_add", lun)
                qmp(control, "qom-set", {"path": "/machine/peripheral/flash",
                                         "property": "attached", "value": True})
            if "LAB_SATA_SHA256 " in line:
                correct_sata = line.strip().split()[-1] == hashlib.sha256(truth).hexdigest()
            if "LAB_SUCCESS" in line:
                success = True
    assert vm.wait(timeout=10) == 0 and success and correct_sata, "guest tests failed"
    assert source.read_bytes() == truth, "source image changed"
    print("PASS: all synthetic source bytes unchanged after shutdown")
finally:
    if vm.poll() is None:
        vm.kill()
        vm.wait()
