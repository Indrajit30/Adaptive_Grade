import json
from decimal import Decimal

from sqlalchemy import func, select

from backend.app.models import ConfirmedTranscription, ProviderCall, SourceImage
from backend.app.services import workflow
from backend.tests.test_answer_revisions import legacy_paper
from backend.tests.test_automatic_exams import isolated_doc, numeric_question
from backend.tests.test_openai_grading import mock_sdk, question, response_body
from backend.tests.test_transcriptions import context as context


def criterion(
    cid,
    *,
    value="2.18",
    points="2",
    recognition="resolved",
    structure="resolved",
    grading="resolved",
    status="answered",
    flags=None,
):
    return {
        "criterion_id": cid,
        "observed_status": status,
        "observed_answer": value,
        "observed_working": [],
        "alternative_readings": [],
        "inferred_interpretation": None,
        "recognition": recognition,
        "structure": structure,
        "grading": grading,
        "points": points,
        "reason": "Supported by the visible student work",
        "citations": [
            {
                "source_id": "image",
                "bbox": [0.1, 0.1, 0.8, 0.8],
                "quote": value or "Blank answer area",
            }
        ],
        "flags": flags or [],
    }


def visual_sdk(monkeypatch, proposal, *, model="gpt-5.4-mini"):
    body = response_body(proposal)
    body["model"] = model

    def prepare(request):
        sent = json.loads(request.content)
        payload = json.loads(sent["input"][0]["content"][0]["text"])
        target = payload["image_sources"][0]["source_id"]
        for item in proposal["criteria"]:
            for citation in item["citations"]:
                citation["source_id"] = target
        body["model"] = sent["model"]
        body["output"][0]["content"][0]["text"] = json.dumps(proposal)

    return mock_sdk(monkeypatch, body, on_request=prepare)


def start(client, doc, paper_id, **changes):
    return client.post(
        f"/api/v1/assignments/{changes.pop('assignment_id')}/runs",
        json={
            "rubric_version_id": doc["rubric_version_id"],
            "submission_ids": [paper_id],
            "idempotency_key": "visual-run",
            "provider": "openai",
            "allow_live": True,
            "content_authorized": True,
            "spend_cap_usd": "0.5",
            "grading_strategy": "ocr_assisted_visual",
            **changes,
        },
    )


def prepared(context, session, monkeypatch, q=None):
    client, _, settings = context
    doc, assignment = isolated_doc(
        client, session, settings, q or question().model_dump(mode="json")
    )
    paper = legacy_paper(client, doc, monkeypatch)
    settings = settings.model_copy(update={"visual_max_attempts": 1})
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    return client, doc, paper, assignment, settings


def test_missing_transcription_does_not_block_original_image_grading(context, session, monkeypatch):
    client, doc, paper, assignment, _ = prepared(context, session, monkeypatch)
    calls = visual_sdk(
        monkeypatch, {"question_id": "Q1", "criteria": [criterion("method"), criterion("result")]}
    )
    response = start(client, doc, paper, assignment_id=assignment)
    assert response.status_code == 202, response.text
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grades["total"] == "4.00" and grades["status"] == "READY_FOR_APPROVAL"
    assert len(calls) == 1
    sent = json.loads(calls[0].content)
    assert any(c["type"] == "input_image" for c in sent["input"][0]["content"])
    payload = json.loads(sent["input"][0]["content"][0]["text"])
    assert payload["optional_transcription"] == []
    assert grades["questions"][0]["criteria"][0]["evidence"][0]["quote_verified"] is False
    assert session.scalar(select(func.count()).select_from(ConfirmedTranscription)) == 0
    assert session.scalar(select(func.count()).select_from(SourceImage)) == 1


def test_plausible_alternative_digits_cannot_be_auto_resolved_from_the_key(
    context, session, monkeypatch
):
    client, doc, paper, assignment, _ = prepared(context, session, monkeypatch)
    ambiguous = criterion("result")
    ambiguous["alternative_readings"] = ["2.18", "2.78"]
    ambiguous["reason"] = "The middle digit in part (b) could be 1 or 7, changing the result."
    ambiguous["inferred_interpretation"] = "The written result may be 2.18 or 2.78."
    visual_sdk(monkeypatch, {"question_id": "Q1", "criteria": [criterion("method"), ambiguous]})
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grades["total"] is None
    first, second = grades["questions"][0]["criteria"]
    assert first["points"] == "2"
    assert second["points"] is None
    assert second["assessment"]["recognition"] == "uncertain"
    assert second["reason"] == ambiguous["reason"]
    assert second["assessment"]["alternative_readings"] == ["2.18", "2.78"]
    assert second["assessment"]["inferred_interpretation"] == ambiguous["inferred_interpretation"]


def test_verification_render_failure_preserves_the_primary_result(context, session, monkeypatch):
    from backend.app.services import visual_sources

    client, doc, paper, assignment, settings = prepared(context, session, monkeypatch)
    monkeypatch.setattr(
        workflow, "get_settings", lambda: settings.model_copy(update={"visual_max_attempts": 2})
    )
    original = visual_sources.sources

    def sources(*args, **kwargs):
        if kwargs.get("context") != "crop":
            raise workflow.WorkflowError(422, "Synthetic renderer failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(visual_sources, "sources", sources)
    calls = visual_sdk(
        monkeypatch,
        {
            "question_id": "Q1",
            "criteria": [
                criterion("method"),
                criterion("result", points=None, recognition="uncertain", status="ambiguous"),
            ],
        },
    )
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grades["questions"][0]["criteria"][0]["points"] == "2"
    assert grades["questions"][0]["criteria"][1]["points"] is None
    assert len(calls) == 1


def test_oversized_images_use_bounded_renditions_without_dropping_pages(
    context, session, monkeypatch
):
    from uuid import UUID

    from backend.app.api.dependencies import Actor
    from backend.app.models import AnswerSegment, Submission
    from backend.app.services import visual_sources

    client, doc, paper, _, settings = prepared(context, session, monkeypatch)
    seen = []

    def image(_session, _actor, _document, page, bbox, **kwargs):
        dpi = kwargs.get("dpi", 250)
        seen.append((page, dpi))
        return {"page": page, "png": b"x" * (25 * 1024**2) if dpi == 250 else b"small"}

    monkeypatch.setattr(visual_sources, "image", image)
    sub = session.get(Submission, UUID(paper))
    segment = session.scalar(select(AnswerSegment).where(AnswerSegment.submission_id == sub.id))
    images, flags = visual_sources.sources(
        session, Actor(settings.dev_tenant_id, settings.dev_user_id), sub, segment, question_id="Q1"
    )
    assert not flags and [p["page"] for p in images] == [1]
    assert seen == [(1, 250), (1, 200)]


def test_recovered_job_displays_current_results_without_changing_failed_history(
    context, session, monkeypatch
):
    from uuid import UUID

    from backend.app.api.dependencies import Actor
    from backend.app.domain.documents import AutomaticExamCreate
    from backend.app.models import AutomaticExam, Run, Submission
    from backend.app.services import automatic_exams

    client, _, settings = context
    doc, _ = isolated_doc(client, session, settings, question().model_dump(mode="json"))
    actor = Actor(settings.dev_tenant_id, settings.dev_user_id)
    job_data = automatic_exams.create(
        session,
        actor,
        UUID(doc["id"]),
        AutomaticExamCreate(
            idempotency_key="recover-view",
            pseudonym="Synthetic",
            spend_cap_usd="0.5",
            allow_live=True,
            content_authorized=True,
        ),
    )
    paper_id = legacy_paper(client, doc, monkeypatch)
    job = session.get(AutomaticExam, UUID(job_data["id"]))
    paper = session.get(Submission, UUID(paper_id))
    run = Run(
        tenant_id=actor.tenant_id,
        assignment_id=paper.assignment_id,
        rubric_version_id=paper.rubric_version_id,
        idempotency_key="recovered",
        status="COMPLETED",
        spend_cap_usd="0.5",
    )
    session.add(run)
    session.flush()
    job.run_id, job.submission_id, job.status, job.error_code = (
        run.id,
        paper.id,
        "FAILED",
        "prior-render-failure",
    )
    paper.status = "REVIEW_REQUIRED"
    session.commit()
    displayed = automatic_exams.view(session, job)
    assert displayed["status"] == "REVIEW_REQUIRED"
    assert displayed["recovered_from_failure"] is True
    assert displayed["error_code"] is None
    assert job.status == "FAILED" and job.error_code == "prior-render-failure"


def test_later_question_failure_cannot_roll_back_saved_visual_marks(context, session, monkeypatch):
    from uuid import UUID, uuid4

    from backend.app.api.dependencies import Actor
    from backend.app.domain.grading import CriterionScore, Evidence, GradeResult
    from backend.app.domain.requests import AssignmentCreate
    from backend.app.domain.rubric import Rubric
    from backend.app.seed import COURSE_ID
    from backend.app.services import documents, visual_grading
    from backend.tests.test_documents import make_pdf

    client, _, settings = context
    actor = Actor(settings.dev_tenant_id, settings.dev_user_id)
    assignment = workflow.create_assignment(
        session,
        actor,
        AssignmentCreate(course_id=COURSE_ID, title="Synthetic checkpoint", max_points="8"),
    )
    first = question()
    second = first.model_copy(update={"id": "Q2"})
    rubric = workflow.create_rubric(
        session, actor, UUID(assignment["id"]), Rubric(max_points="8", questions=[first, second])
    )
    workflow.approve_rubric(session, actor, UUID(rubric["id"]), rubric["revision"])
    doc = documents.upload(
        session, actor, UUID(assignment["id"]), make_pdf(["scan"], image_only=True), str(uuid4())
    )
    paper = legacy_paper(client, doc, monkeypatch)

    def grade(_session, _actor, _run, _submission, _segment, q, file, _context):
        if q.id == "Q2":
            raise RuntimeError("Synthetic later-question failure")
        result = GradeResult(
            question_id=q.id,
            answer_status="answered",
            grading_strategy="direct_visual",
            criteria=[
                CriterionScore(
                    id=c.id,
                    points=c.max_points,
                    reason="Synthetic visible evidence",
                    evidence=[
                        Evidence(
                            file_id=str(file.id),
                            sha256=file.sha256,
                            page=1,
                            excerpt="Synthetic answer",
                        )
                    ],
                )
                for c in q.criteria
            ],
        )
        return result, "openai-visual", "synthetic", 1, "synthetic", None

    monkeypatch.setattr(visual_grading, "grade", grade)
    response = client.post(
        f"/api/v1/assignments/{assignment['id']}/runs",
        json={
            "rubric_version_id": rubric["id"],
            "submission_ids": [paper],
            "idempotency_key": "checkpoint",
            "provider": "openai",
            "allow_live": True,
            "content_authorized": True,
            "spend_cap_usd": "0.5",
            "grading_strategy": "direct_visual",
        },
    )
    assert response.status_code == 500
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grades["status"] == "FAILED"
    assert grades["questions"][0]["points"] == "4.00"
    assert grades["questions"][1]["points"] is None


def test_unreadable_criterion_keeps_other_marks_and_provisional_total(
    context, session, monkeypatch
):
    client, doc, paper, assignment, _ = prepared(context, session, monkeypatch)
    visual_sdk(
        monkeypatch,
        {
            "question_id": "Q1",
            "criteria": [
                criterion("method"),
                criterion(
                    "result", value="2.?8", points=None, recognition="uncertain", status="ambiguous"
                ),
            ],
        },
    )
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grades["total"] is None
    assert Decimal(grades["provisional_points"]) == 2
    assert Decimal(grades["unresolved_maximum"]) == 2
    assert grades["questions"][0]["criteria"][0]["points"] == "2"
    assert grades["questions"][0]["criteria"][1]["points"] is None
    assert grades["status"] == "REVIEW_REQUIRED"


def test_clearly_wrong_numeric_answer_stays_wrong(context, session, monkeypatch):
    client, doc, paper, assignment, _ = prepared(context, session, monkeypatch, numeric_question())
    visual_sdk(
        monkeypatch,
        {"question_id": "Q2", "criteria": [criterion("result", value="2.78", points="3")]},
    )
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert Decimal(grades["total"]) == 0
    assessment = grades["questions"][0]["criteria"][0]["assessment"]
    assert assessment["observed_answer"] == "2.78" and "2.18" in assessment["expected_answer"]


def test_invalid_score_only_invalidates_its_criterion(context, session, monkeypatch):
    client, doc, paper, assignment, _ = prepared(context, session, monkeypatch)
    visual_sdk(
        monkeypatch,
        {"question_id": "Q1", "criteria": [criterion("method"), criterion("result", points="200")]},
    )
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert Decimal(grades["provisional_points"]) == 2 and grades["total"] is None


def test_crossed_out_answer_is_not_scored_as_final(context, session, monkeypatch):
    client, doc, paper, assignment, _ = prepared(context, session, monkeypatch, numeric_question())
    visual_sdk(
        monkeypatch,
        {
            "question_id": "Q2",
            "criteria": [criterion("result", value="2.18", points="3", status="crossed_out")],
        },
    )
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grades["total"] is None and grades["questions"][0]["criteria"][0]["points"] is None


def test_uncertain_cache_can_be_escalated_and_targeted_retry_keeps_other_criteria(
    context, session, monkeypatch
):
    client, doc, paper, assignment, settings = prepared(context, session, monkeypatch)
    visual_sdk(
        monkeypatch,
        {
            "question_id": "Q1",
            "criteria": [
                criterion("method"),
                criterion("result", points=None, recognition="uncertain", status="ambiguous"),
            ],
        },
    )
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    original = client.get(f"/api/v1/submissions/{paper}/grades").json()
    first = original["questions"][0]["criteria"][0]
    calls = visual_sdk(monkeypatch, {"question_id": "Q1", "criteria": [criterion("result")]})
    result = start(
        client,
        doc,
        paper,
        assignment_id=assignment,
        idempotency_key="targeted",
        question_ids=["Q1"],
        criterion_ids={"Q1": ["result"]},
    )
    assert result.status_code == 202, result.text
    updated = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert updated["total"] == "4.00"
    assert updated["questions"][0]["criteria"][0] == first
    assert len(updated["questions"][0]["attempts"]) == 2 and len(calls) == 1
    payload = json.loads(json.loads(calls[0].content)["input"][0]["content"][0]["text"])
    assert [c["id"] for c in payload["approved_context"]["criteria"]] == ["result"]


def test_recognition_correction_queues_targeted_regrade_and_retains_history(
    context, session, monkeypatch
):
    from backend.app.models import SourceCorrection
    from backend.app.services import visual_regrading

    client, doc, paper, assignment, settings = prepared(context, session, monkeypatch)
    visual_sdk(
        monkeypatch,
        {
            "question_id": "Q1",
            "criteria": [
                criterion("method"),
                criterion(
                    "result", value="2.?8", points=None, recognition="uncertain", status="ambiguous"
                ),
            ],
        },
    )
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    before = client.get(f"/api/v1/submissions/{paper}/grades").json()
    payload = {
        "expected_revision": before["revision"],
        "idempotency_key": "human-reading",
        "question_id": "Q1",
        "criterion_ids": ["result"],
        "kind": "recognition",
        "text": "2.18",
        "reason": "Checked the original digit",
        "allow_live": True,
        "content_authorized": True,
        "spend_cap_usd": "0.1",
    }
    corrected = client.post(f"/api/v1/submissions/{paper}/source-corrections", json=payload)
    assert corrected.status_code == 201, corrected.text
    assert corrected.json()["run"]["mode"] == "visual_background"
    calls = visual_sdk(monkeypatch, {"question_id": "Q1", "criteria": [criterion("result")]})
    assert visual_regrading.process_one(session.get_bind().engine, settings)
    session.expire_all()
    after = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert after["total"] == "4.00" and after["status"] == "READY_FOR_APPROVAL"
    assert before["questions"][0]["criteria"][0] == after["questions"][0]["criteria"][0]
    assert len(after["questions"][0]["attempts"]) == 2
    sent = json.loads(json.loads(calls[0].content)["input"][0]["content"][0]["text"])
    assert sent["human_source_corrections"][0]["text"] == "2.18"
    assert session.scalar(select(func.count()).select_from(SourceCorrection)) == 1
    assert session.scalar(select(func.count()).select_from(ConfirmedTranscription)) == 0
    assert (
        client.post(f"/api/v1/submissions/{paper}/source-corrections", json=payload).json()[
            "correction_id"
        ]
        == corrected.json()["correction_id"]
    )


def test_structural_uncertainty_expands_context_and_preserves_clear_criteria(
    context, session, monkeypatch
):
    client, doc, paper, assignment, settings = prepared(context, session, monkeypatch)
    settings = settings.model_copy(update={"visual_max_attempts": 2})
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    proposal = {
        "question_id": "Q1",
        "criteria": [
            criterion("method"),
            criterion("result", value=None, points=None, structure="uncertain", status="ambiguous"),
        ],
    }
    calls = visual_sdk(monkeypatch, proposal)
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    assert len(calls) == 2
    second = json.loads(json.loads(calls[1].content)["input"][0]["content"][0]["text"])
    assert [c["id"] for c in second["approved_context"]["criteria"]] == ["result"]
    assert second["image_sources"][0]["bbox"] == [0, 0, 1, 1]
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert Decimal(grades["provisional_points"]) == 2


def test_follow_through_scope_only_regrades_known_dependencies():
    from types import SimpleNamespace

    from backend.app.services.visual_regrading import affected

    rubric = SimpleNamespace(
        content={
            "questions": [
                {"id": "Q1", "criteria": [{"id": "value"}]},
                {
                    "id": "Q2",
                    "depends_on": ["Q1"],
                    "criteria": [
                        {"id": "dependent", "math_check": {"inputs": [{"question_id": "Q1"}]}},
                        {"id": "independent", "math_check": {"inputs": []}},
                    ],
                },
                {"id": "Q3", "criteria": [{"id": "unrelated"}]},
            ]
        }
    )
    assert affected(rubric, "Q1", ["value"]) == {"Q1": ["value"], "Q2": ["dependent"]}


def test_human_numeric_correction_regrades_locally_without_another_ai_call(
    context, session, monkeypatch
):
    from backend.app.services import visual_regrading

    client, doc, paper, assignment, settings = prepared(
        context, session, monkeypatch, numeric_question()
    )
    calls = visual_sdk(
        monkeypatch,
        {
            "question_id": "Q2",
            "criteria": [
                criterion(
                    "result", value="2.?8", points=None, recognition="uncertain", status="ambiguous"
                )
            ],
        },
    )
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    before = client.get(f"/api/v1/submissions/{paper}/grades").json()
    response = client.post(
        f"/api/v1/submissions/{paper}/source-corrections",
        json={
            "expected_revision": before["revision"],
            "idempotency_key": "observed-number",
            "question_id": "Q2",
            "criterion_ids": ["result"],
            "kind": "recognition",
            "text": "2.78",
            "reason": "Read the visible digit",
            "allow_live": True,
            "content_authorized": True,
            "spend_cap_usd": "0.1",
        },
    )
    assert response.status_code == 201, response.text
    assert visual_regrading.process_one(session.get_bind().engine, settings)
    session.expire_all()
    after = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert Decimal(after["total"]) == 0 and after["status"] == "READY_FOR_APPROVAL"
    assert after["questions"][0]["criteria"][0]["assessment"]["observed_answer"] == "2.78"
    assert len(calls) == 1


def test_compatible_clear_visual_result_is_reused_without_new_provider_charge(
    context, session, monkeypatch
):
    client, doc, paper, assignment, _ = prepared(context, session, monkeypatch)
    calls = visual_sdk(
        monkeypatch, {"question_id": "Q1", "criteria": [criterion("method"), criterion("result")]}
    )
    assert start(client, doc, paper, assignment_id=assignment).status_code == 202
    assert (
        start(
            client,
            doc,
            paper,
            assignment_id=assignment,
            idempotency_key="cached-repeat",
            question_ids=["Q1"],
        ).status_code
        == 202
    )
    assert len(calls) == 1
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 1


def test_budget_exhaustion_is_unprocessed_and_never_zero_or_repeated(context, session, monkeypatch):
    client, doc, paper, assignment, _ = prepared(context, session, monkeypatch)
    calls = visual_sdk(
        monkeypatch, {"question_id": "Q1", "criteria": [criterion("method"), criterion("result")]}
    )
    assert (
        start(client, doc, paper, assignment_id=assignment, spend_cap_usd="0.000001").status_code
        == 202
    )
    grades = client.get(f"/api/v1/submissions/{paper}/grades").json()
    assert grades["total"] is None and all(
        c["points"] is None for c in grades["questions"][0]["criteria"]
    )
    assert all(c["evaluation_status"] == "unprocessed" for c in grades["questions"][0]["criteria"])
    assert calls == []
