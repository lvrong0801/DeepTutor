"""Derive Web scenario test-case counts from their current stored artifacts."""

import asyncio
import json
import logging
from collections.abc import Iterable
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.config.minio_client import MinIOClient
from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType
from deeptutor.testlab_backend.models.web_function import WebSubFunction

logger = logging.getLogger(__name__)


def count_web_test_cases(content: str | bytes) -> int:
    """Count cases in every supported persisted JSON shape."""
    if isinstance(content, bytes):
        content = content.decode("utf-8-sig")
    parsed = json.loads(content)
    if isinstance(parsed, list):
        return len(parsed)
    if isinstance(parsed, dict):
        cases = parsed.get("test_cases")
        if not isinstance(cases, list):
            cases = parsed.get("cases")
        if isinstance(cases, list):
            return len(cases)
    raise ValueError("Web test cases must be an array or contain a cases array")


async def sync_sub_function_case_counts(
    session: AsyncSession,
    sub_functions: Iterable[WebSubFunction | UUID],
) -> dict[UUID, int | None]:
    """Return verified counts and repair stale metadata without editing artifacts.

    None means that at least one artifact could not be read or parsed. In that
    case both persisted and returned counts retain their last known values.
    The caller owns the transaction; no commit happens inside this helper.
    """
    scene_items = list(sub_functions)
    scene_ids = [item if isinstance(item, UUID) else item.id for item in scene_items]
    if not scene_ids:
        return {}
    attachments = (
        await session.execute(
            select(Attachment).where(
                Attachment.entity_id.in_(scene_ids),
                Attachment.entity_type == AttachmentEntityType.WEB_TEST_CASE,
            )
        )
    ).scalars().all()
    counts: dict[UUID, int | None] = {scene_id: 0 for scene_id in scene_ids}
    for attachment in attachments:
        if counts.get(attachment.entity_id) is None:
            continue
        try:
            content = await asyncio.to_thread(
                MinIOClient.download_file, attachment.object_name
            )
            count = count_web_test_cases(content)
        except Exception:
            logger.warning(
                "Cannot reconcile test-case count for attachment %s; keeping last known count",
                attachment.id,
                exc_info=True,
            )
            counts[attachment.entity_id] = None
        else:
            counts[attachment.entity_id] = (counts.get(attachment.entity_id) or 0) + count

    changed = False
    for item in scene_items:
        if isinstance(item, UUID):
            continue
        count = counts[item.id]
        if count is not None and item.total_test_cases != count:
            item.total_test_cases = count
            item.updated_at = datetime.now(timezone.utc)
            changed = True
    if changed:
        await session.flush()
    return counts
