"""Local-only recognition preparation and comparison. Never dispatches paid calls."""

import argparse
import json
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from backend.app.config import Settings
from backend.app.domain.recognition import RecognitionPlan
from backend.app.services import recognition
from backend.app.services.workflow import WorkflowError


def read_json(path):
    if path.stat().st_size > 2 * 1024**2:
        raise ValueError("Recognition JSON exceeds the input limit")
    return json.loads(path.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare")
    prepare.add_argument("pdf", type=Path)
    prepare.add_argument("--plan", type=Path, required=True)
    prepare.add_argument("--output", type=Path, required=True)
    attach = commands.add_parser("attach")
    attach.add_argument("run", type=Path)
    attach.add_argument("--region", required=True)
    attach.add_argument("--request", type=Path, required=True)
    attach.add_argument("--truth", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            settings = Settings(
                _env_file=None,
                llm_provider="fake",
                live_api_enabled=False,
                vision_transcription_enabled=False,
            )
            if args.pdf.stat().st_size > settings.max_upload_bytes:
                raise ValueError("PDF exceeds the upload limit")
            report = recognition.prepare(
                args.pdf.read_bytes(),
                RecognitionPlan.model_validate(read_json(args.plan)),
                args.output,
                settings,
            )
            print(
                json.dumps(
                    {
                        "output": str(args.output),
                        "pages": report["page_count"],
                        "regions": len(report["regions"]),
                        "provider_calls": 0,
                    }
                )
            )
        else:
            manifest = read_json(args.run / "manifest.json")
            envelope = read_json(args.request)
            outcome = recognition.saved_outcome(manifest, args.region, envelope)
            report = {
                "outcome": outcome.model_dump(mode="json"),
                "costs": {
                    key: envelope["request"].get(key)
                    for key in (
                        "actual_cost_usd",
                        "reserved_cost_usd",
                        "unreconciled_calls",
                        "cost_basis",
                    )
                },
                "original_vs_variant": "not_measured",
                "recognition_accuracy": None,
            }
            if args.truth:
                report["recognition_accuracy"] = recognition.compare(outcome, read_json(args.truth))
            path = args.run / f"recognition-{uuid4()}.json"
            recognition.save_json(path, report)
            print(
                json.dumps(
                    {
                        "output": str(path),
                        "status": outcome.status,
                        "human_review_required": True,
                        "new_provider_calls": 0,
                    }
                )
            )
    except ValidationError:
        parser.exit(2, "Recognition step failed: invalid source, region or result schema.\n")
    except WorkflowError as exc:
        parser.exit(2, f"Recognition step failed: {exc.message}\n")
    except (OSError, KeyError):
        parser.exit(2, "Recognition step failed: check file access, fields and output directory.\n")
    except ValueError as exc:
        parser.exit(2, f"Recognition step failed: {str(exc)[:200]}\n")


if __name__ == "__main__":
    main()
