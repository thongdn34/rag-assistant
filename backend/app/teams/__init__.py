"""Microsoft Teams adapter (SPEC §7), off unless `TEAMS_ENABLED=true`.

A bot and a search message extension in front of the same `AgentService`, tools, policy, approvals and
audit as the web portal. `auth` checks the inbound token, `service` handles activities, `cards` builds the
Adaptive Cards and `connector` sends the bot's own messages.
"""
