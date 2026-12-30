"""Save private cost snapshots from the running local app; never make provider calls."""

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from uuid import uuid4

from backend.app.services.cost_reports import csv_report


def save_report(report, root):
    root = Path(root)
    if root.is_symlink():
        raise ValueError("Cost report directory must not be a symlink")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    folder = root / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8])
    folder.mkdir(mode=0o700)
    outputs = {"costs.json": json.dumps(report, indent=2) + "\n"}
    outputs.update(
        {kind + ".csv": csv_report(report, kind) for kind in ("assignments", "papers", "calls")}
    )
    for name, content in outputs.items():
        fd = os.open(folder / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as target:
            target.write(content)
    return folder


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--output", type=Path, default=Path(".local/testing/costs"))
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Supply a local app port between 1024 and 65535")
    try:
        # Use the running app's database/auth context, not a possibly different .env database.
        with urlopen(f"http://127.0.0.1:{args.port}/api/v1/testing/costs", timeout=60) as response:
            report = json.load(response)
        folder = save_report(report, args.output)
    except (OSError, ValueError, HTTPError, URLError):
        parser.exit(
            1,
            "Could not save costs; check the local app and output-folder permissions.\n",
        )
    print(f"Saved private cost report: {folder}")
    print(
        f"Assignments: {len(report['assignments'])}; "
        f"provider calls: {report['totals']['call_count']}"
    )


if __name__ == "__main__":
    main()
