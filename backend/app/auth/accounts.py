"""Questions about the accounts in the database that more than one part asks."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User

SSO_DATA_IN_DEMO_MODE = (
    "This database holds SSO users, so demo sign-on would open their company's data to anyone. "
    "Start it with AUTH_MODE=oidc (docker-compose.sso.yml), or use another database for a demo."
)


async def has_sso_users(session: AsyncSession) -> bool:
    """Has anybody ever signed in with the company directory here? Read from the data, not the settings, so a
    command run without the SSO compose file is still caught."""
    return await session.scalar(select(User.id).where(User.external_id.is_not(None)).limit(1)) is not None
