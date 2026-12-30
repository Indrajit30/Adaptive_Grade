"""Editable display names; original intake and grade records remain unchanged."""

from sqlalchemy import select

from backend.app.models import AutomaticExam, PaperLabel


def label_for_job(session, job):
    return session.scalar(
        select(PaperLabel).where(PaperLabel.tenant_id == job.tenant_id, PaperLabel.job_id == job.id)
    )


def submission_name(session, paper):
    name = session.scalar(
        select(PaperLabel.name)
        .join(
            AutomaticExam,
            (AutomaticExam.id == PaperLabel.job_id)
            & (AutomaticExam.tenant_id == PaperLabel.tenant_id),
        )
        .where(AutomaticExam.tenant_id == paper.tenant_id, AutomaticExam.submission_id == paper.id)
    )
    return name or paper.pseudonym


def rename(session, actor, identifier, data):
    from backend.app.models import DocumentUpload
    from backend.app.services import automatic_exams
    from backend.app.services import workflow as flow

    job = automatic_exams.access(session, actor, identifier)
    doc = flow.scoped(session, actor, DocumentUpload, job.document_id, lock=True)
    flow.assignment_access(session, actor, doc.assignment_id, write=True, instructor=True)
    label = label_for_job(session, job)
    flow.check_revision(label.revision if label else 0, data.expected_revision)
    previous = label.name if label else job.pseudonym
    if label:
        label.name = data.name.strip()
    else:
        label = PaperLabel(tenant_id=actor.tenant_id, job_id=job.id, name=data.name.strip())
        session.add(label)
    flow.audit(
        session,
        actor,
        "paper.renamed",
        job.id,
        "Paper display name changed",
        previous_name=previous,
        name=data.name.strip(),
    )
    session.commit()
    return automatic_exams.view(session, job)
