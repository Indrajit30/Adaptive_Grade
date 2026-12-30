from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import select

from backend.app.models import Assignment, AutomaticExam, ConfirmedTranscription, RubricVersion
from backend.app.services.automatic_exams import automatic_strategy
from backend.tests.test_automatic_exams import isolated_doc, start, tick
from backend.tests.test_documents import make_pdf
from backend.tests.test_openai_grading import mock_sdk, question, response_body
from backend.tests.test_rubric_imports import SCHEME, new_assignment, upload
from backend.tests.test_rubric_imports import import_client as import_client
from backend.tests.test_transcriptions import context as context


def test_uploaded_rubric_needs_no_human_review_attestation(import_client, session):
    assignment = new_assignment(import_client)
    source = upload(import_client, make_pdf([SCHEME]), assignment=assignment).json()
    result = import_client.post(
        f"/api/v1/assignments/{assignment}/use-uploaded-rubric", json={"import_id": source["id"]}
    )
    assert result.status_code == 200, result.text
    rubric = result.json()
    assert rubric["state"] == "APPROVED"
    assert rubric["rubric"]["source"]["reviewed"] is False
    assert rubric["rubric"]["unresolved_flags"] == []
    repeated = import_client.post(
        f"/api/v1/assignments/{assignment}/use-uploaded-rubric", json={"import_id": source["id"]}
    )
    assert repeated.json()["id"] == rubric["id"]


def test_unclear_rubric_stops_before_exam_grading(import_client, session):
    assignment = new_assignment(import_client)
    source = upload(
        import_client, make_pdf(["Q1\nCorrect work, marks unspecified"]), assignment=assignment
    ).json()
    result = import_client.post(
        f"/api/v1/assignments/{assignment}/use-uploaded-rubric", json={"import_id": source["id"]}
    )
    assert result.status_code == 422
    assert (
        session.scalar(select(RubricVersion).where(RubricVersion.assignment_id == UUID(assignment)))
        is None
    )


def test_auto_route_uses_text_for_clean_extraction_and_images_for_scan_content():
    rubric = SimpleNamespace(content={"questions": [{"id": "Q1"}]})
    page = {
        "number": 1,
        "text": "Q1\nStudent answer",
        "flags": [],
        "lines": [
            {"text": "Q1", "start": 0, "end": 2},
            {"text": "Student answer", "start": 3, "end": 17},
        ],
    }
    doc = SimpleNamespace(extraction={"pages": [page]})
    assert automatic_strategy(doc, rubric) == "text_only"
    page["flags"] = ["IMAGE_CONTENT_PRESENT"]
    assert automatic_strategy(doc, rubric) == "ocr_assisted_visual"
    page["text"], page["lines"] = "", []
    assert automatic_strategy(doc, rubric) == "ocr_assisted_visual"


def test_auto_request_pins_the_selected_route(context, session):
    client, _, settings = context
    doc, _ = isolated_doc(
        client,
        session,
        settings,
        question().model_dump(mode="json"),
        raw=make_pdf(["Q1\nThe student's typed explanation."]),
    )
    result = start(client, doc, grading_strategy="auto")
    assert result.status_code == 201, result.text
    assert session.get(AutomaticExam, UUID(result.json()["id"])).grading_strategy == "text_only"


def test_unused_assignment_takes_its_total_from_the_rubric(import_client, session):
    assignment = new_assignment(import_client)
    raw = make_pdf(["Q1 (6 marks)\nCorrect method [3 marks]\nCorrect result [3 marks]"])
    source = upload(import_client, raw, assignment=assignment).json()
    result = import_client.post(
        f"/api/v1/assignments/{assignment}/use-uploaded-rubric", json={"import_id": source["id"]}
    )
    assert result.status_code == 200, result.text
    assert session.get(Assignment, UUID(assignment)).max_points == 6


def test_two_inputs_complete_typed_grading_without_intermediate_human_actions(
    context, session, monkeypatch
):
    client, _, settings = context
    assignment = new_assignment(client)
    scheme = upload(client, make_pdf([SCHEME]), assignment=assignment).json()
    used = client.post(
        f"/api/v1/assignments/{assignment}/use-uploaded-rubric", json={"import_id": scheme["id"]}
    )
    assert used.status_code == 200, used.text
    doc = client.post(
        f"/api/v1/assignments/{assignment}/documents",
        content=make_pdf(["Q1\nStudent answer"]),
        headers={"Content-Type": "application/pdf", "Idempotency-Key": "exam"},
    ).json()
    result = start(client, doc, grading_strategy="auto")
    assert result.status_code == 201, result.text
    calls = mock_sdk(
        monkeypatch,
        response_body(
            {
                "question_id": "Q1",
                "criteria": [
                    {
                        "criterion_id": cid,
                        "points": "2",
                        "rationale": "Supported by the answer",
                        "citations": [{"source_id": "s0", "quote": "Student answer"}],
                    }
                    for cid in ["c1", "c2"]
                ],
                "flags": [],
            }
        ),
    )
    assert tick(session, settings) and tick(session, settings)
    saved = client.get(f"/api/v1/automatic-exams/{result.json()['id']}").json()
    grades = client.get(f"/api/v1/submissions/{saved['submission_id']}/grades").json()
    assert grades["total"] == "4.00", grades
    assert grades["approved_by"] is None
    assert grades["cost"]["known_cost_usd"] != "0"
    assert len(calls) == 1
    assert session.scalar(select(ConfirmedTranscription)) is None


def test_scan_automatically_uses_visual_grading_without_a_transcription_gate(
    context, session, monkeypatch
):
    from backend.tests.test_automatic_recognition import dispatch, layout
    from backend.tests.test_visual_grading import criterion, visual_sdk

    client, _, settings = context
    doc, _ = isolated_doc(client, session, settings, question().model_dump(mode="json"))
    result = start(client, doc, grading_strategy="auto")
    assert result.status_code == 201, result.text
    job = session.get(AutomaticExam, UUID(result.json()["id"]))
    assert job.grading_strategy == "ocr_assisted_visual"
    tick(session, settings)
    layout_calls = dispatch(
        monkeypatch,
        session,
        settings,
        layout(
            regions=[
                {
                    "question_id": "Q1",
                    "bbox": [0.05, 0.05, 0.95, 0.95],
                    "anchor": "Question 1",
                    "uncertain": False,
                }
            ]
        ),
    )
    from backend.app.services import automatic_recognition

    assert automatic_recognition.process_one(session.get_bind().engine, settings)
    session.expire_all()
    calls = visual_sdk(
        monkeypatch,
        {
            "question_id": "Q1",
            "criteria": [
                criterion("method"),
                criterion("result"),
            ],
        },
    )
    assert tick(session, settings) and tick(session, settings)
    saved = client.get(f"/api/v1/automatic-exams/{result.json()['id']}").json()
    grades = client.get(f"/api/v1/submissions/{saved['submission_id']}/grades").json()
    assert grades["total"] == "4.00", grades
    assert grades["questions"][0]["grading_strategy"] == "ocr_assisted_visual"
    assert len(layout_calls) == len(calls) == 1
    assert session.scalar(select(ConfirmedTranscription)) is None


def test_pasted_answers_complete_text_grading_without_recognition(context, session, monkeypatch):
    client, _, settings = context
    assignment = new_assignment(client)
    scheme = upload(client, make_pdf([SCHEME]), assignment=assignment).json()
    used = client.post(
        f"/api/v1/assignments/{assignment}/use-uploaded-rubric", json={"import_id": scheme["id"]}
    )
    assert used.status_code == 200, used.text
    doc = client.post(
        f"/api/v1/assignments/{assignment}/documents",
        content=b"Q1\nStudent answer",
        headers={"Content-Type": "text/plain", "Idempotency-Key": "exam"},
    ).json()
    result = start(client, doc, grading_strategy="auto")
    assert result.status_code == 201, result.text
    calls = mock_sdk(
        monkeypatch,
        response_body(
            {
                "question_id": "Q1",
                "criteria": [
                    {
                        "criterion_id": cid,
                        "points": "2",
                        "rationale": "Supported by the answer",
                        "citations": [{"source_id": "s0", "quote": "Student answer"}],
                    }
                    for cid in ["c1", "c2"]
                ],
                "flags": [],
            }
        ),
    )
    assert tick(session, settings) and tick(session, settings)
    saved = client.get(f"/api/v1/automatic-exams/{result.json()['id']}").json()
    grades = client.get(f"/api/v1/submissions/{saved['submission_id']}/grades").json()
    assert grades["total"] == "4.00", grades
    assert grades["approved_by"] is None
    assert grades["cost"]["known_cost_usd"] != "0"
    assert len(calls) == 1
    assert session.scalar(select(ConfirmedTranscription)) is None

    from backend.app.models import RecognitionJob

    assert session.scalar(select(RecognitionJob)) is None
    assert grades["questions"][0]["source"]["kind"] == "text"


def test_pasted_shorthand_key_is_accepted_without_ai_or_invented_source_review(
    import_client, session
):
    assignment = new_assignment(import_client, maximum="3")
    source = upload(
        import_client,
        b"Q1) a 1 mark\nQ2) b 1 mark\nQ3) c 1 mark",
        assignment=assignment,
        mime="text/plain",
    ).json()
    result = import_client.post(
        f"/api/v1/assignments/{assignment}/use-uploaded-rubric",
        json={"import_id": source["id"], "expected_max_points": "3"},
    )
    assert result.status_code == 200, result.text
    rubric = result.json()["rubric"]
    assert rubric["max_points"] == "3"
    assert [q["expected"]["choice"] for q in rubric["questions"]] == ["A", "B", "C"]
    assert rubric["source"]["reviewed"] is False
