"""Generate a clearly synthetic typed PDF, without reading any user submission."""

import argparse
import json
from pathlib import Path

import pymupdf

from backend.app.seed import FIXTURES


def typed_pdf() -> bytes:
    sample = json.loads((FIXTURES / "submission.json").read_text())
    with pymupdf.open() as document:
        for value in ["Q1: B", "Q2: 2.18\nQ3: " + sample["answers"][2]["text"]]:
            page = document.new_page(width=700, height=900)
            page.insert_text((72, 72), value, fontsize=10)
        document.set_metadata(
            {"title": "Synthetic statistics submission", "author": "AdaptiveGrade demo"}
        )
        return document.tobytes()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(".local/demo/typed-statistics.pdf"))
    output = parser.parse_args().output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(typed_pdf())
    print(f"Synthetic PDF created: {output}")
