"""Builds the real adapter from settings (only called when `TEAMS_ENABLED=true`)."""

from datetime import timedelta

from app.agent.service import AgentService
from app.core.settings import Settings
from app.teams.auth import SigningKeys, TokenVerifier
from app.teams.connector import BotConnector
from app.teams.identity import directory_sender, mapped_sender
from app.teams.service import TeamsAdapter


def build_teams_adapter(settings: Settings, agent: AgentService) -> TeamsAdapter:
    app_id, tenant_id, password = (
        settings.teams_app_id,
        settings.teams_tenant_id,
        settings.teams_app_password,
    )
    if not (settings.teams_enabled and app_id and tenant_id and password):
        raise ValueError("The Teams adapter is not configured.")  # settings validation refuses this earlier
    if settings.sign_on == "oidc":
        lookup = directory_sender(settings.issuer, timedelta(hours=settings.teams_directory_max_age_hours))
    else:
        lookup = mapped_sender(settings.teams_user_map)
    return TeamsAdapter(
        verifier=TokenVerifier(app_id, SigningKeys(), settings.teams_service_url_hosts),
        connector=BotConnector(app_id, password, tenant_id),
        agent=agent,
        tenant_id=tenant_id,
        lookup=lookup,
        rate_limit=settings.rate_limit_chat,
    )
