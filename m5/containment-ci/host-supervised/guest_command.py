"""Construct the fixed supervised VM command after durable owner admission."""
from pathlib import Path
import re

ROOT = Path("/var/lib/writ-m5a12-attempts")


def command(run_id):
    if not isinstance(run_id,str) or not re.fullmatch("[0-9a-f]{64}",run_id):
        raise ValueError("invalid host attempt")
    work=ROOT/run_id
    # The reader operates on the stopped disk. No guest channel reaches the controller.
    return ["/usr/bin/qemu-system-x86_64","-nodefaults","-no-user-config","-no-reboot",
            "-name","writ-ci-"+run_id,"-machine","q35,accel=kvm","-cpu","host","-smp","2","-m","4096",
            "-monitor","none","-display","none","-serial","none","-nic","none",
            "-drive",f"file={work}/guest.qcow2,format=qcow2,if=virtio",
            "-drive",f"file={work}/seed.iso,format=raw,media=cdrom,readonly=on"]


def admitted_command(db, run_id, now):
    argv=command(run_id)
    row=db.execute("""UPDATE attempts SET state='running'
                      WHERE id=? AND state='admitted' AND deadline>?
                      AND EXISTS (SELECT 1 FROM pending_status WHERE attempt_id=attempts.id)
                      AND NOT EXISTS (SELECT 1 FROM publication_intent)
                      RETURNING deadline""",
                   (run_id,now)).fetchone()
    if not row:
        raise ValueError("guest lacks unused current owner admission with acknowledged pending status")
    return argv,row[0]-now
