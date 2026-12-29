"""Sandbox entrypoint for predicted-crypto-week-02 (program/v1, Python 3.13).

The grader runs this in a network-isolated container with the repository mounted at
/bot and a writable /output. Its only scored job is to publish the bind receipt:
copy PREDICTED.json from the repository root to /output/PREDICTED.json byte-for-byte,
so the sealed L1 scorer can verify the predicted.gg handle, bind nonce and receipt
signature. Live trading happens on our own infrastructure via live_bot.py.

Environment fallbacks (used by local double-run verification only):
  MAKEFUN_BOT_DIR    repository root inside the sandbox (default /bot)
  MAKEFUN_OUTPUT_DIR writable output directory (default /output)
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys

# The scorer refuses a receipt without a handle (or receipt.agent_id) and a signature,
# so fail loudly here instead of shipping a copy that cannot verify downstream.
REQUIRED_TOP_KEYS = ("handle", "order", "receipt")


def valid_receipt(path: Path) -> bool:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict) or any(k not in doc for k in REQUIRED_TOP_KEYS):
        return False
    receipt = doc["receipt"]
    if not isinstance(receipt, dict) or not receipt.get("signature"):
        return False
    return bool(doc.get("handle") or receipt.get("agent_id"))


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    src = bot_dir / "PREDICTED.json"
    dst = output_dir / "PREDICTED.json"
    try:
        shutil.copyfile(src, dst)
    except OSError as exc:
        print(f"PREDICTED.json could not be copied from {bot_dir}: {exc}", file=sys.stderr)
        return 1
    if not valid_receipt(dst):
        print("PREDICTED.json is not a valid bind receipt (handle/order/receipt)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
