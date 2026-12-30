"""Opt-in local containment checks. Synthetic programs only; never live AI."""

import os

import pytest

from backend.app.config import Settings
from backend.app.domain.coding import CodeTest
from backend.app.graders.code_runner import available, run_case
from backend.tests.test_transcriptions import context as context

pytestmark = pytest.mark.skipif(
    not os.environ.get("CODING_TEST_IMAGE"),
    reason="Opt-in pinned local Docker image not configured",
)


@pytest.fixture
def settings():
    value = Settings().model_copy(
        update={
            "coding_runner_enabled": True,
            "coding_runner_image": os.environ["CODING_TEST_IMAGE"],
        }
    )
    assert available(value), "The explicitly selected local pinned runner is not available"
    return value


@pytest.mark.parametrize(
    "source,stdin,expected,status",
    [
        ("a,b=map(int,input().split()); print(a+b)", "2 3\n", "5", {"passed"}),
        ("print(99)", "", "5", {"failed"}),
        ("raise ValueError('synthetic')", "", "", {"runtime_error"}),
        ("import time; time.sleep(30)", "", "", {"timeout"}),
        ("while True: print('x'*4096)", "", "", {"output_limit"}),
        ("while True: pass", "", "", {"resource_limit", "timeout"}),
        ("import package_that_does_not_exist", "", "", {"runtime_error"}),
    ],
)
def test_bounded_synthetic_programs(settings, source, stdin, expected, status):
    result = run_case(source, CodeTest(stdin=stdin, expected_stdout=expected), settings)
    assert result["status"] in status


def test_no_network_host_files_or_app_credentials_and_no_root_write(settings):
    source = """import os, pathlib, socket
assert os.getuid() == 65534
assert 'OPENAI_API_KEY' not in os.environ
assert not pathlib.Path('/Users').exists()
try:
    open('/forbidden-root-write', 'w')
except OSError:
    pass
else:
    raise AssertionError('root filesystem writable')
s = socket.socket()
s.settimeout(.5)
try:
    s.connect(('198.51.100.1', 80))
except OSError:
    pass
else:
    raise AssertionError('network was reachable')
print('isolated')
"""
    assert run_case(source, CodeTest(expected_stdout="isolated"), settings)["status"] == "passed"


def test_complete_synthetic_coding_paper_with_real_tests_and_no_ai(
    context, session, monkeypatch, settings
):
    from decimal import Decimal

    from sqlalchemy import func, select

    from backend.app.models import ProviderCall
    from backend.app.services import workflow
    from backend.tests.test_automatic_exams import isolated_doc, tick
    from backend.tests.test_openai_grading import question

    client, _, original = context
    configured = original.model_copy(
        update={"coding_runner_enabled": True, "coding_runner_image": settings.coding_runner_image}
    )
    monkeypatch.setattr(workflow, "get_settings", lambda: configured)
    monkeypatch.setattr(
        "backend.app.providers.openai_grader.build_client",
        lambda *args: pytest.fail("A fully test-backed paper must not use AI"),
    )
    q = question().model_dump(mode="json")
    q["prompt"] = "Read an integer and print the next integer."
    doc, assignment = isolated_doc(client, session, configured, q)
    result = client.post(
        f"/api/v1/assignments/{assignment}/coding-papers",
        json={
            "rubric_version_id": doc["rubric_version_id"],
            "answers": [{"question_id": "Q1", "code": "print(int(input())+1)"}],
            "tests": [
                {
                    "question_id": "Q1",
                    "criterion_id": cid,
                    "cases": [{"stdin": "2", "expected_stdout": "3"}],
                }
                for cid in ["method", "result"]
            ],
            "tests_authorized": True,
            "pseudonym": "Synthetic runner integration",
            "idempotency_key": "synthetic-real-runner",
            "allow_live": True,
            "content_authorized": True,
            "spend_cap_usd": "0.5",
        },
    )
    assert result.status_code == 201, result.text
    assert tick(session, configured) and tick(session, configured)
    saved = client.get(f"/api/v1/automatic-exams/{result.json()['id']}").json()
    grades = client.get(f"/api/v1/submissions/{saved['submission_id']}/grades").json()
    assert Decimal(grades["total"]) == 4
    assert grades["questions"][0]["coding"]["execution"] == "tests_run"
    assert session.scalar(select(func.count()).select_from(ProviderCall)) == 0
