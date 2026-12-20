#!/usr/bin/env python3
"""Hlídač disku houbař (USB WD Elements předaný do VM 110).

12. 12. 2026 18:24 se disk na hostiteli odpojil a znovu připojil (asi při
zapojování nového disku); VM držela starý popisovač, četla nuly, exFAT
hlásil chyby a přepnul se jen pro čtení -- nic nehrálo ani se nestahovalo
skoro 2 hodiny, než si toho někdo všiml. Oprava: na pve
`qm shutdown 110 --timeout 180 && qm start 110` (ne fsck).

Každou minutu (opentify-houbar-watch.timer) kontroluje:
- /mnt/houbar je připojený a zapisovatelný (rw, ne ro),
- jádro od minula nehlásí chyby exFAT / I/O na disku,
- jde přečíst kousek souboru z media,
- systémový disk VM (/) není plný (OP-500 20. 12. 2026: log analyzeru ho
  zaplnil na 100 %, API vracelo 500 a workery se zasekly).
Při problému push do ntfy (NTFY_URL z /opt/opentify/.env), dokud trvá,
připomene každou hodinu; po návratu do pořádku pošle "v pořádku".

Spuštění ručně: houbar_watch.py check   (bez pushe: --dry)
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path("/opt/opentify")
MOUNT = "/mnt/houbar"
MEDIA = Path(MOUNT) / "opentify" / "media"
STATE = Path("/var/lib/houbar-watch/state.json")
REMIND_S = 3600
KERNEL_PATTERNS = ("exfat-fs", "i/o error", "remounting filesystem read-only", "buffer i/o error")
ROOT_FULL_PCT = 90
FIX = "Oprava: na pve 'qm shutdown 110 --timeout 180 && qm start 110' (ne fsck)."


def _notify(title: str, message: str, priority: int, dry: bool) -> None:
    url = ""
    try:
        for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
            if line.startswith("NTFY_URL="):
                url = line.split("=", 1)[1].strip()
    except OSError:
        pass
    if dry or not url:
        print(f"[push] {title}: {message}")
        return
    base, topic = url.rstrip("/").rsplit("/", 1)
    body = json.dumps({"topic": topic, "title": title, "message": message, "priority": priority, "tags": ["floppy_disk"]})
    req = urllib.request.Request(base + "/", data=body.encode(), headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=20).read()


def _mount_problem() -> str | None:
    out = subprocess.run(["findmnt", "-n", "-o", "OPTIONS", MOUNT], capture_output=True, text=True)
    if out.returncode != 0 or not out.stdout.strip():
        return "houbař není připojený"
    opts = out.stdout.strip().split(",")
    if "ro" in opts:
        return "houbař je jen pro čtení (exFAT se přepnul po chybě)"
    return None


def _kernel_problem(since_s: int) -> str | None:
    out = subprocess.run(
        ["journalctl", "-k", "--no-pager", "-o", "cat", "--since", f"-{since_s}s"], capture_output=True, text=True
    )
    src = subprocess.run(["findmnt", "-n", "-o", "SOURCE", MOUNT], capture_output=True, text=True).stdout.strip()
    dev = os.path.basename(src).rstrip("0123456789") if src else ""  # /dev/sdb1 -> sdb
    bad = [
        line
        for line in out.stdout.splitlines()
        if any(p in line.lower() for p in KERNEL_PATTERNS) and ("exfat" in line.lower() or (dev and dev in line))
    ]
    if not bad:
        return None
    return f"jádro hlásí chyby disku ({len(bad)}×), např.: {bad[-1][:160]}"


def _read_problem() -> str | None:
    try:
        with os.scandir(MEDIA) as it:
            files = [e.path for _, e in zip(range(500), it) if e.is_file()]
        if not files:
            return "ve složce media na houbaři nejsou žádné soubory"
        with open(random.choice(files), "rb") as fh:
            fh.read(65536)
        return None
    except OSError as e:
        return f"čtení z houbaře selhalo: {e}"


def _root_problem() -> str | None:
    try:
        st = os.statvfs("/")
    except OSError as e:
        return f"místo na systémovém disku VM nejde změřit: {e}"
    used = (st.f_blocks - st.f_bavail) * 100 / st.f_blocks
    if used < ROOT_FULL_PCT:
        return None
    free_gb = st.f_bavail * st.f_frsize / 1e9
    return (
        f"systémový disk VM je plný na {int(used)} % (volno {free_gb:.1f} GB); "
        "největší bývají logy kontejnerů v /var/lib/docker/containers"
    )


# Každý disk má vlastní stav i hodinové připomínání: výstraha jednoho disku
# nesmí umlčet první výstrahu druhého (Revizor k OP-501).
DISKS = {
    "houbar": ("Opentify: problém s diskem houbař", "Opentify: houbař zase v pořádku", " " + FIX),
    "root": ("Opentify: problém se systémovým diskem", "Opentify: systémový disk zase v pořádku", ""),
}


def _step(disk: str, problems: list[str], st: dict, now: float, dry: bool) -> dict:
    bad_title, ok_title, fix = DISKS[disk]
    if problems:
        if not st.get("bad") or now - st.get("last_push", 0) > REMIND_S:
            _notify(bad_title, "; ".join(problems) + "." + fix, 5, dry)
            st["last_push"] = now
        st["bad"] = True
        st.setdefault("bad_since", now)
        return st
    if st.get("bad"):
        mins = round((now - st.get("bad_since", now)) / 60)
        _notify(ok_title, f"Problém trval asi {mins} min.", 3, dry)
    return {}


def check(dry: bool) -> int:
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        state = {}
    if "disks" not in state:  # starý tvar: stav jen pro houbaře nahoře
        old = {k: state[k] for k in ("bad", "last_push", "bad_since") if k in state}
        state = {"last_run": state.get("last_run"), "disks": {"houbar": old}}
    now = time.time()
    since = int(min(max(now - (state.get("last_run") or now - 120), 60), 900)) + 5
    found = {
        "houbar": [p for p in (_mount_problem(), _kernel_problem(since), _read_problem()) if p],
        "root": [p for p in (_root_problem(),) if p],
    }
    disks = state["disks"]
    for disk, problems in found.items():
        disks[disk] = _step(disk, problems, disks.get(disk, {}), now, dry)
    state["last_run"] = now
    if not dry:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state))
    allp = found["houbar"] + found["root"]
    print("; ".join(allp) if allp else "ok")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] != "check":
        print(__doc__)
        sys.exit(2)
    sys.exit(check(dry="--dry" in sys.argv))
