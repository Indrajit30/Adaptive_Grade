import json
from decimal import Decimal
from uuid import UUID

import pytest
from sqlalchemy import func, select

from backend.app.api.dependencies import Actor
from backend.app.config import get_settings
from backend.app.domain.recognition import RecognitionPlan
from backend.app.domain.rubric import Question
from backend.app.models import Attempt, ConfirmedTranscription, Decision, Run, Submission
from backend.app.providers import trial_grader
from backend.app.services import exam_trial, transcriptions, workflow
from backend.tests.test_documents import make_pdf, upload_pdf
from backend.tests.test_documents import pdf_client as pdf_client
from backend.tests.test_workflow import approve


def test_trial_creates_only_diagnostic_records_and_rejects_duplicate_dispatch(
    pdf_client, session, monkeypatch, tmp_path
):
    approve(pdf_client)
    document = upload_pdf(pdf_client, make_pdf(["Q1: B", "Q2: 2.18\nQ3: written answer"])).json()
    actor = Actor(get_settings().dev_tenant_id, get_settings().dev_user_id)
    settings = workflow.get_settings().model_copy(
        update={
            "live_api_enabled": True,
            "vision_transcription_enabled": True,
            "llm_provider": "openai",
            "run_budget_usd": Decimal("1"),
            "monthly_budget_usd": Decimal("1"),
        }
    )
    plan = RecognitionPlan(
        source_sha256=document["sha256"],
        regions=[
            {"id": "r1", "question_id": "Q1", "page": 1, "bbox": [0, 0, 1, 1]},
            {"id": "r2", "question_id": "Q2", "page": 2, "bbox": [0, 0, 1, 0.5]},
            {"id": "r3", "question_id": "Q3", "page": 2, "bbox": [0, 0.5, 1, 1]},
        ],
    )
    calls = []

    def recognize(_session, _actor, _doc, data):
        calls.append(data)
        assert data.allow_live and data.content_authorized
        assert data.spend_cap_usd <= Decimal("0.15")
        return {
            "status": "COMPLETED",
            "proposal": {
                "text": "Visible student work",
                "status": "ambiguous",
                "uncertainties": [{"quote": "work", "description": "Check this word"}],
            },
        }

    def grade(**kwargs):
        assert kwargs["sources"][0]["extraction_status"] == "ambiguous"
        return {"proposed_total": str(kwargs["question"].max_points)}, None

    monkeypatch.setattr(transcriptions, "create_request", recognize)
    monkeypatch.setattr(trial_grader, "generate", grade)
    report = exam_trial.execute(
        session,
        actor,
        UUID(document["id"]),
        plan,
        cap=Decimal("1"),
        token="diagnostic-test",
        directory=tmp_path / "trial",
        settings=settings,
    )
    assert report["official_grade"] is False and report["human_verified"] is False
    assert len(report["readings"]) == 3 and len(report["grades"]) == 3
    assert len(calls) == 3
    for model in (Submission, Attempt, ConfirmedTranscription, Decision):
        assert session.scalar(select(func.count()).select_from(model)) == 0
    assert session.get(Run, UUID(report["trial_id"])).status == "COMPLETED"
    with pytest.raises(workflow.WorkflowError, match="already started"):
        exam_trial.execute(
            session,
            actor,
            UUID(document["id"]),
            plan,
            cap=Decimal("1"),
            token="diagnostic-test",
            directory=tmp_path / "again",
            settings=settings,
        )
    assert len(calls) == 3


def question():
    return Question(
        id="Q1",
        type="text",
        max_points="4",
        reference_answer="Approved method",
        criteria=[{"id": "c1", "description": "Method", "max_points": "4", "increment": "0.5"}],
    )


def wire(points="3.5", quote="visible method"):
    return json.dumps(
        {
            "question_id": "Q1",
            "criteria": [
                {
                    "criterion_id": "c1",
                    "points": points,
                    "citations": [{"source_id": "s0", "quote": quote}],
                    "rationale": "Diagnostic method credit",
                }
            ],
            "flags": [],
        }
    )


def test_trial_scores_require_exact_evidence_valid_bounds_and_unverified_label():
    sources = [
        {"source_id": "s0", "text": "visible method [unclear]", "page": 1, "bbox": [0, 0, 1, 1]}
    ]
    result = trial_grader.convert(wire(), question(), sources)
    assert result["proposed_total"] == "3.5"
    assert result["human_verified"] is False
    assert "UNVERIFIED_EXTRACTION" in result["flags"]
    for payload in [
        wire("5"),
        wire("0.3"),
        wire("NaN"),
        wire(quote="invented"),
        wire(quote="[unclear]"),
    ]:
        with pytest.raises(ValueError):
            trial_grader.convert(payload, question(), sources)
    result = trial_grader.convert(wire(points=None), question(), sources)
    assert result["proposed_total"] is None


def test_trial_rejects_caps_above_authorized_total_before_dispatch(session, tmp_path):
    settings = get_settings().model_copy(
        update={
            "live_api_enabled": True,
            "vision_transcription_enabled": True,
            "run_budget_usd": Decimal("2"),
            "monthly_budget_usd": Decimal("2"),
        }
    )
    with pytest.raises(workflow.WorkflowError, match="caps"):
        exam_trial.execute(
            session,
            None,
            None,
            None,
            cap=Decimal("1"),
            token="bad",
            directory=tmp_path / "bad",
            settings=settings,
        )
    assert not (tmp_path / "bad").exists()


def test_direct_image_baseline_keeps_image_quotes_unverified():
    from backend.app.providers.image_trial_grader import convert

    sources = [{"source_id": "s0", "page": 1, "bbox": [0, 0, 1, 1]}]
    result = convert(wire(), question(), sources)
    assert result["proposed_total"] == "3.5"
    assert result["criteria"][0]["evidence"][0]["image_quote_verified"] is False
    assert result["human_verified"] is False
    assert "UNVERIFIED_IMAGE_EVIDENCE" in result["flags"]
    with pytest.raises(ValueError):
        convert(wire("5"), question(), sources)
    with pytest.raises(ValueError):
        convert(wire(), question(), [])
