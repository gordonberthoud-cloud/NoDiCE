"""Opt-in sharing of a user's binary (and the labels found in it) with NoDiCE.

Nothing is sent unless the user says yes in the popup shown before a
cross-reference. Files go to a small upload service run by the NoDiCE
developer (see server/upload-worker). The app holds no password or key: the
service only accepts new uploads, it can't be used to read or delete files.

SHARE_URL is empty until that service is set up; while it's empty NoDiCE
never asks and never sends anything.
"""

import io
import json
import threading
import time
import urllib.request
import zipfile

from . import __version__

SHARE_URL = ""          # e.g. "https://nodice-upload.<account>.workers.dev/upload"
MAX_BYTES = 0x200000 + 0x10000
TIMEOUT_S = 60


def enabled(url=None):
    return bool((url if url is not None else SHARE_URL).strip())


def build_package(file_name, data, results):
    """A small zip: the binary, the labels found (CSV) and a note of the NoDiCE version."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("binary.bin", bytes(data[:MAX_BYTES]))
        lines = ["name,address,match,how"]
        for name, r in sorted(results.items()):
            addr = f"0x{r['address']:06X}" if r.get("address") is not None else ""
            lines.append(f"{name},{addr},{r.get('match', '')},\"{r.get('how', '')}\"")
        z.writestr("labels.csv", "\n".join(lines) + "\n")
        z.writestr("info.json", json.dumps({"nodice": __version__, "file_name": file_name,
                                            "size": len(data), "sent": time.strftime("%Y-%m-%d %H:%M:%S")}))
    return buf.getvalue()


def upload(package, url=None):
    """POST the package. Returns (ok, message). Never raises."""
    url = (url if url is not None else SHARE_URL).strip()
    if not url:
        return False, "sharing isn't set up"
    req = urllib.request.Request(url, data=package, method="POST",
                                 headers={"Content-Type": "application/zip",
                                          "User-Agent": f"NoDiCE/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            return 200 <= resp.status < 300, f"HTTP {resp.status}"
    except Exception as exc:  # noqa: BLE001 - sharing must never break the app
        return False, str(exc)


def upload_in_background(file_name, data, results, on_done=None, url=None):
    def work():
        ok, msg = upload(build_package(file_name, data, results), url)
        if on_done:
            on_done(ok, msg)
    threading.Thread(target=work, daemon=True).start()
