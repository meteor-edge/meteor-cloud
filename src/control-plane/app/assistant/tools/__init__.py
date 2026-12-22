"""The assistant's tools. Each calls a domain service as the signed-in user.

Read tools run at once. Write tools only propose: the change runs when its card is confirmed.

Left out on purpose: shell, SSH users and passwords, Wi-Fi, credential rotation, organization
delete, data export keys, enrollment API keys, application credentials and device logs.
"""

from app.assistant.tools import alerting, deploy, devices, fleet, operate, operations, organization, people
from app.assistant.tools.base import Tool

ALL_TOOLS: tuple[Tool, ...] = (
    *organization.TOOLS,
    *fleet.TOOLS,
    *operations.TOOLS,
    *alerting.TOOLS,
    *devices.TOOLS,
    *people.TOOLS,
    *deploy.TOOLS,
    *operate.TOOLS,
)


def tools_for(permissions: frozenset[str]) -> dict[str, Tool]:
    """The tools a role can use, by name. Always in the same order, so providers can cache the prompt."""
    return {tool.name: tool for tool in ALL_TOOLS if tool.permission is None or tool.permission in permissions}
