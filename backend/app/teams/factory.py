"""Builds the real adapter from settings (only called when `TEAMS_ENABLED=true`)."""

from app.agent.service import AgentService
from app.core.settings import Settings
from app.teams.auth import SigningKeys, TokenVerifier
from app.teams.connector import BotConnector
from app.teams.service import TeamsAdapter


def build_teams_adapter(settings: Settings, agent: AgentService) -> TeamsAdapter:
    app_id, tenant_id, password = (
        settings.teams_app_id,
        settings.teams_tenant_id,
        settings.teams_app_password,
    )
    if not (settings.teams_enabled and app_id and tenant_id and password):
        raise ValueError("The Teams adapter is not configured.")  # settings validation refuses this earlier
    return TeamsAdapter(
        verifier=TokenVerifier(app_id, SigningKeys(), settings.teams_service_url_hosts),
        connector=BotConnector(app_id, password, tenant_id),
        agent=agent,
        tenant_id=tenant_id,
        user_map=settings.teams_user_map,
        rate_limit=settings.rate_limit_chat,
    )
