"""Removal markers isolate archived papers without rewriting immutable grades or billing."""

from sqlalchemy import select

from backend.app.models import PaperArchive


def submission_ids(tenant_id):
    return select(PaperArchive.submission_id).where(PaperArchive.tenant_id == tenant_id)


def document_ids(tenant_id):
    return select(PaperArchive.document_id).where(PaperArchive.tenant_id == tenant_id)


def contains(session, tenant_id, *, submission_id=None, document_id=None):
    field = PaperArchive.submission_id if submission_id else PaperArchive.document_id
    return (
        session.scalar(
            select(PaperArchive.id)
            .where(
                PaperArchive.tenant_id == tenant_id,
                field == (submission_id or document_id),
            )
            .limit(1)
        )
        is not None
    )
