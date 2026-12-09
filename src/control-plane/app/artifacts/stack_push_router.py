"""`meteorcli stack push`: save stack versions with a registry token (HTTP Basic, like `docker login`)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Response

from app.artifacts.dependencies import ArtifactSvc
from app.artifacts.schemas import ArtifactResponse, StackSave, StackSaveResponse
from app.registry.router import RegistrySvc, basic_token, enforce_registry_rate_limit
from app.registry.service import StackPusher

router = APIRouter(
    prefix="/api/v1/registry/stacks",
    tags=["registry"],
    dependencies=[Depends(enforce_registry_rate_limit)],
)


def stack_pusher(
    response: Response,
    presented: Annotated[str | None, Depends(basic_token)],
    registry: RegistrySvc,
) -> StackPusher:
    """A registry token with the access "stack"; 401 for any other password, 403 for other tokens."""
    response.headers["Cache-Control"] = "no-store"
    return registry.stack_pusher(presented=presented)


Pusher = Annotated[StackPusher, Depends(stack_pusher)]


@router.get("", response_model=list[ArtifactResponse])
def list_stacks(pusher: Pusher, service: ArtifactSvc) -> list[ArtifactResponse]:
    """The newest version of each stack of the token's organization."""
    return service.list_stacks(pusher)


@router.get("/{name:path}", response_model=ArtifactResponse)
def get_stack(name: str, pusher: Pusher, service: ArtifactSvc) -> ArtifactResponse:
    """The newest version of one stack, with its services."""
    return service.latest_stack(pusher, name)


@router.post("", response_model=StackSaveResponse, status_code=201)
def push_stack(payload: StackSave, pusher: Pusher, service: ArtifactSvc) -> StackSaveResponse:
    """Save the stack's next version (or the given one): images pinned, Compose file rendered and stored."""
    return service.save_stack_with_token(pusher, payload)
