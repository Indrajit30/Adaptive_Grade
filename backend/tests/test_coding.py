"""Offline source, scoring, access and model-routing checks for coding papers."""

import json
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from backend.app.api.dependencies import Actor, get_actor
from backend.app.graders import code_runner
from backend.app.main import app
from backend.app.models import AutomaticExam, DocumentUpload, ProviderCall
from backend.app.services import documents, workflow
from backend.tests.test_automatic_exams import isolated_doc, tick
from backend.tests.test_openai_grading import grader_context as grader_context
from backend.tests.test_openai_grading import mock_sdk, question, response_body
from backend.tests.test_three_tier_cascade import MODELS, configured
from backend.tests.test_transcriptions import context as context

CODE = 's = """\nQ2\n"""\nprint(int(input()) + 1)\n'


def paper(context, session, monkeypatch):
    client, _, settings = context
    doc, assignment = isolated_doc(client, session, settings, question().model_dump(mode="json"))
    settings = configured(settings).model_copy(update={"openai_model": MODELS[0]})
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    data = {
        "rubric_version_id": doc["rubric_version_id"],
        "answers": [{"question_id": "Q1", "code": CODE}],
        "tests": [
            {
                "question_id": "Q1",
                "criterion_id": cid,
                "cases": [{"stdin": "PRIVATE_INPUT", "expected_stdout": "PRIVATE_EXPECTED"}],
            }
            for cid in ["method", "result"]
        ],
        "tests_authorized": True,
        "pseudonym": "Synthetic code",
        "idempotency_key": "code-paper",
        "allow_live": True,
        "content_authorized": True,
        "spend_cap_usd": "0.5",
    }
    return client, doc, assignment, settings, data


@pytest.mark.parametrize(
    "outcome,expected", [("passed", "4"), ("failed", "0"), ("timeout", "0"), ("unavailable", None)]
)
def test_code_tests_score_only_mapped_criteria_and_infrastructure_is_not_zero(
    context, session, monkeypatch, outcome, expected
):
    client, _, assignment, settings, data = paper(context, session, monkeypatch)
    monkeypatch.setattr(code_runner, "run_case", lambda *args: {"status": outcome})
    created = client.post(f"/api/v1/assignments/{assignment}/coding-papers", json=data)
    assert created.status_code == 201, created.text
    job = created.json()
    assert tick(session, settings) and tick(session, settings)
    saved = client.get(f"/api/v1/automatic-exams/{job['id']}").json()
    grades = client.get(f"/api/v1/submissions/{saved['submission_id']}/grades").json()
    assert (Decimal(grades["total"]) if grades["total"] is not None else None) == (
        Decimal(expected) if expected else None
    )
    assert grades["questions"][0]["answer_text"] == CODE  # Q2 inside a string never remaps source.
    assert grades["questions"][0]["coding"]["execution"] == (
        "not_run" if outcome == "unavailable" else "tests_run"
    )
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0
    assert grades["status"] != "APPROVED"
    assert (
        client.post(f"/api/v1/assignments/{assignment}/coding-papers", json=data).json()["id"]
        == job["id"]
    )
    changed = {**data, "grading_style": "lenient"}
    assert (
        client.post(f"/api/v1/assignments/{assignment}/coding-papers", json=changed).status_code
        == 409
    )
    if outcome == "unavailable":
        assert grades["status"] == "REVIEW_REQUIRED"
        assert "not a student error" in grades["questions"][0]["criteria"][0]["reason"]
    defaults = client.get(
        f"/api/v1/assignments/{assignment}/coding-tests",
        params={"rubric_version_id": data["rubric_version_id"]},
    ).json()
    assert defaults["tests"] == data["tests"]
    job_row = session.get(AutomaticExam, UUID(job["id"]))
    doc = session.get(DocumentUpload, job_row.document_id)
    actor = Actor(settings.dev_tenant_id, settings.dev_user_id)
    assert CODE.encode() in documents.original_bytes(session, actor, doc)


def test_code_review_uses_luna_terra_only_and_does_not_send_hidden_test_values(
    context, session, monkeypatch
):
    client, _, assignment, settings, data = paper(context, session, monkeypatch)
    data["tests"] = data["tests"][1:]  # Result is tested; method is independently reviewed.
    monkeypatch.setattr(code_runner, "run_case", lambda *args: {"status": "passed"})
    body = response_body()

    def respond(request):
        sent = json.loads(request.content)
        payload = json.loads(sent["input"][0]["content"])
        assert "PRIVATE_INPUT" not in request.content.decode()
        assert "PRIVATE_EXPECTED" not in request.content.decode()
        assert payload["coding_context"]["tests"][0]["criterion_id"] == "result"
        assert [c["id"] for c in payload["approved_context"]["criteria"]] == ["method"]
        proposal = {
            "question_id": "Q1",
            "criteria": [
                {
                    "criterion_id": "method",
                    "points": None if sent["model"] == MODELS[0] else "2",
                    "rationale": "The source uses the required operation.",
                    "citations": [{"source_id": "s0", "quote": CODE}],
                }
            ],
            "flags": ["UNCERTAIN"] if sent["model"] == MODELS[0] else [],
        }
        body["model"] = sent["model"]
        body["output"][0]["content"][0]["text"] = json.dumps(proposal)

    calls = mock_sdk(monkeypatch, body, on_request=respond)
    job = client.post(f"/api/v1/assignments/{assignment}/coding-papers", json=data).json()
    assert tick(session, settings) and tick(session, settings)
    saved = client.get(f"/api/v1/automatic-exams/{job['id']}").json()
    grades = client.get(f"/api/v1/submissions/{saved['submission_id']}/grades").json()
    assert Decimal(grades["total"]) == 4
    assert [json.loads(c.content)["model"] for c in calls] == MODELS[:2]
    assert Decimal(grades["cost"]["known_cost_usd"]) > 0


def test_coding_scope_authorization_and_missing_source_are_validated_before_execution(
    context, session, monkeypatch
):
    client, _, assignment, _, data = paper(context, session, monkeypatch)
    calls = []
    monkeypatch.setattr(code_runner, "run_case", lambda *args: calls.append(args))
    for changes in [
        {"answers": []},
        {"tests_authorized": False},
        {
            "tests": [
                {
                    "question_id": "Q99",
                    "criterion_id": "method",
                    "cases": [{"expected_stdout": "1"}],
                }
            ]
        },
    ]:
        result = client.post(
            f"/api/v1/assignments/{assignment}/coding-papers", json={**data, **changes}
        )
        assert result.status_code == 422, result.text
    app.dependency_overrides[get_actor] = lambda: Actor(uuid4(), uuid4())
    try:
        assert (
            client.post(f"/api/v1/assignments/{assignment}/coding-papers", json=data).status_code
            == 404
        )
    finally:
        app.dependency_overrides.pop(get_actor, None)
    assert calls == []


def test_python_syntax_failure_never_claims_execution(context, session, monkeypatch):
    client, _, assignment, settings, data = paper(context, session, monkeypatch)
    data["answers"][0]["code"] = "def broken(:"
    monkeypatch.setattr(
        code_runner, "run_case", lambda *args: pytest.fail("Syntax-invalid source must not execute")
    )
    job = client.post(f"/api/v1/assignments/{assignment}/coding-papers", json=data).json()
    assert tick(session, settings) and tick(session, settings)
    saved = client.get(f"/api/v1/automatic-exams/{job['id']}").json()
    grades = client.get(f"/api/v1/submissions/{saved['submission_id']}/grades").json()
    assert grades["questions"][0]["coding"]["execution"] == "syntax_error"
    assert Decimal(grades["total"]) == 0


def test_runner_requires_pinned_local_image_and_uses_no_host_mounts():
    from backend.app.config import Settings

    s = Settings().model_copy(
        update={"coding_runner_enabled": True, "coding_runner_image": "python:latest"}
    )
    assert not code_runner.available(s)
    args = code_runner.docker_args("synthetic", "python@sha256:" + "a" * 64, "print(1)")
    for value in [
        "--network=none",
        "--read-only",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=32",
        "--log-driver=none",
    ]:
        assert value in args
    assert not any(a.startswith(("--volume", "--mount", "--privileged", "--env")) for a in args)


def test_fake_coding_run_cannot_dispatch_paid_review(grader_context, monkeypatch):
    from backend.app.domain.requests import TypedAnswer
    from backend.app.graders.coding import grade

    base, run, evidence = grader_context
    from types import SimpleNamespace

    run = SimpleNamespace(id=run.id, spend_cap_usd=run.spend_cap_usd, options={}, provider="fake")
    monkeypatch.setattr(
        "backend.app.providers.openai_grader.build_client",
        lambda *args: pytest.fail("Fake runs must not call OpenAI"),
    )
    result, _, _, _, _, call = grade(
        engine=base.engine,
        actor=Actor(base.tenant_id, uuid4()),
        run=run,
        question=question(),
        answer=TypedAnswer(question_id="Q1", text="print(1)"),
        evidence=evidence,
        refs=base.sources,
        settings=base.settings,
    )
    assert call is None and all(c.points is None for c in result.criteria)
