"""Questions about the accounts in the database that more than one part asks."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversation, Document, ErpRun, Meeting, Run, User

SSO_DATA_IN_DEMO_MODE = (
    "This database holds SSO users, so demo sign-on would open their company's data to anyone. "
    "Start it with AUTH_MODE=oidc (docker-compose.sso.yml), or use another database for a demo."
)
DEMO_DATA_IN_SSO_MODE = (
    "This database holds what demo visitors did (conversations, runs or uploads of the demo accounts), which "
    "would become the company's data. Use an empty database, or clear it first: python -m scripts.reset_demo "
    "--yes, run in demo mode."
)


async def has_sso_users(session: AsyncSession) -> bool:
    """Has anybody ever signed in with the company directory here? Read from the data, not the settings, so a
    command run without the SSO compose file is still caught."""
    return await session.scalar(select(User.id).where(User.external_id.is_not(None)).limit(1)) is not None


async def has_demo_activity(session: AsyncSession) -> bool:
    """Has a demo account left anything here that the seed does not? The seed uploads its documents and its
    meeting as the demo admin and starts no chat or run."""
    demo = select(User.id).where(User.external_id.is_(None))
    visitors = demo.where(User.role != "admin")
    found = (
        select(Conversation.id).where(Conversation.user_id.in_(demo)),
        select(Run.id).where(Run.user_id.in_(demo)),
        select(ErpRun.id).where(ErpRun.user_id.in_(demo)),
        select(Document.id).where(Document.uploaded_by.in_(visitors)),
        select(Meeting.id).where(Meeting.created_by.in_(visitors)),
    )
    for statement in found:
        if await session.scalar(statement.limit(1)) is not None:
            return True
    return False
