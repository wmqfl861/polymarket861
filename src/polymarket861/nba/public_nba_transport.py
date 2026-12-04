"""Access the fixed public NBA release from the project or its isolated NBA account."""

import os
import stat
import subprocess
from pathlib import Path

from .. import shared_history_public as public
from ..shared_history import _instant, _require
from . import public_finals as finals


_BINDING = Path("/etc/pm861-nba-public-finals")
_READER = "/usr/local/libexec/pm861-nba-public-finals"


def machine(project_machine):
    if os.name == "posix" and _BINDING.exists():
        info = _BINDING.lstat()
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                 "invalid public reader account binding")
        ids = _BINDING.read_text(encoding="ascii").split()
        _require(len(ids) == 2 and all(i.isdecimal() and int(i) > 0 for i in ids) and ids[0] != ids[1],
                 "invalid public reader account binding")
        if os.getuid() == int(ids[0]):
            return int(ids[1])
    return project_machine()


def fixed_request(op):
    _require(op in ("list", "manifest", "read"), "unsupported public operation")
    packet = {"op": op}
    if op != "list":
        packet.update(dataset_id=finals.DATASET, version=finals.VERSION)
    if op == "read":
        packet["paths"] = [finals.SOURCE_PATH]
    return packet


def fixed_response(op, doc):
    """Only these fields from the pinned public release can cross the account boundary."""
    if op == "list":
        rows = doc["entries"]
        _require(all(isinstance(r, dict) and r.get("audience") == "shared" for r in rows), "catalog scope mismatch")
        rows = [r for r in rows if (r.get("dataset_id"), r.get("version"), r.get("publisher"),
                                    r.get("manifest_sha256")) ==
                (finals.DATASET, finals.VERSION, "polymarket861", finals.MANIFEST_SHA256)]
        _require(len(rows) == 1, "pinned public listing unavailable")
        _instant(rows[0]["published_at"])
        _require(all(type(rows[0][k]) is int and rows[0][k] >= 0 for k in ("byte_count", "file_count")),
                 "invalid public release counts")
        fields = ("dataset_id", "version", "publisher", "audience", "manifest_sha256", "published_at",
                  "file_count", "byte_count")
        return {"entries": [{key: rows[0][key] for key in fields}]}
    if op == "manifest":
        _instant(doc["published_at"])
        _require(doc.get("manifest_sha256") == finals.MANIFEST_SHA256
                 and public._sha(public._decode(doc["manifest_b64"])) == finals.MANIFEST_SHA256,
                 "unexpected public manifest")
        return {key: doc[key] for key in ("manifest_sha256", "manifest_b64", "published_at")}
    _require(op == "read" and len(doc["entries"]) == 1, "unexpected public read")
    row = doc["entries"][0]
    _require((row["path"], row["sha256"], row["bytes"]) == (finals.SOURCE_PATH, finals.SOURCE_SHA256, finals.SOURCE_BYTES)
             and public._sha(public._decode(row["body_b64"])) == finals.SOURCE_SHA256, "unexpected public CSV")
    _require(row["receipt_id"] == "exchange-item/v1/db0190d4c885539c60e95f67a633266eb1de9589ca8eaa92ab73199c252164ff"
             and row["source_published_at"] is None and row["publisher_received_at"] is None, "unexpected public receipt")
    _instant(row["center_received_at"])
    _instant(row["published_at"])
    fields = ("path", "sha256", "bytes", "receipt_id", "source_published_at", "publisher_received_at",
              "center_received_at", "published_at", "body_b64")
    return {"entries": [{key: row[key] for key in fields}]}


def request(route, packet):
    op = packet["op"]
    _require(packet == fixed_request(op), "request outside fixed public NBA release")
    if not isinstance(route, int):
        return public._request(route, packet)
    try:
        result = subprocess.run(["/usr/bin/sudo", "-n", "-H", "-u", f"#{route}", "--", _READER],
                                input=(op + "\n").encode("ascii"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=225, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("shared history: fixed NBA public reader unavailable") from None
    received = public._now()
    _require(result.returncode == 0, "fixed NBA public reader failed")
    envelope = public._json(result.stdout)
    response, trace = envelope["response"], envelope["trace"]
    _require(trace["op"] == op, "public operation mismatch")
    return response, {**trace, "relay_received_at": trace["received_at"], "received_at": received,
                      "account_delivery": "fixed NBA release only; response SHA covers the center wire response"}
