"""HTTP routes for the API."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.auth import AuthUser, get_current_user
from app.kubernetes import kubectl
from app.models.schemas import (
    ClustersResponse,
    FeedbackRequest,
    HealthResponse,
    HistoryEntry,
    HistoryItem,
    InvestigateRequest,
    InvestigationStarted,
    InvestigationStatus,
)
from app.services import history, jobs, progress

router = APIRouter()


@router.get("/health", response_model=HealthResponse, tags=["health"])
async def health_check() -> HealthResponse:
    """Simple health check endpoint.

    Used by load balancers, Kubernetes probes, and humans to verify
    the service is up.
    """
    return HealthResponse(status="healthy", service="ai-kubernetes-agent")


@router.get("/clusters", response_model=ClustersResponse, tags=["investigation"])
def list_clusters(_user: AuthUser = Depends(get_current_user)) -> ClustersResponse:
    """List the clusters (kubeconfig contexts) available on this machine."""
    return ClustersResponse(**kubectl.list_contexts())


@router.post(
    "/investigations",
    response_model=InvestigationStarted,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["investigation"],
)
def start_investigation(
    request: InvestigateRequest,
    user: AuthUser = Depends(get_current_user),
) -> InvestigationStarted:
    """Start investigating a cluster in the background.

    Returns the investigation id at once; poll GET /investigations/{id}
    for progress and the result. The optional `context` selects which
    kubeconfig context (cluster) to investigate.
    """
    context = request.context or None
    if context is not None and context not in kubectl.list_contexts()["clusters"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown cluster context '{context}'.",
        )
    try:
        investigation_id = jobs.start(user, context)
    except jobs.TooManyRunning:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="You already have investigations running. Wait for one to finish.",
        )
    return InvestigationStarted(investigation_id=investigation_id)


@router.get("/investigations/{investigation_id}", response_model=InvestigationStatus, tags=["investigation"])
def get_investigation(
    investigation_id: UUID,
    user: AuthUser = Depends(get_current_user),
) -> InvestigationStatus:
    """Progress of one of the caller's investigations, and its result once finished.

    Finished investigations stay here for 10 minutes; after that, read them
    from GET /history/{id}.
    """
    tracker = progress.get(str(investigation_id), owner_id=user.id)
    if tracker is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Investigation not found.")
    return InvestigationStatus(investigation_id=investigation_id, **tracker.snapshot())


@router.get("/history", response_model=list[HistoryItem], tags=["history"])
def list_history(user: AuthUser = Depends(get_current_user)) -> "list[dict]":
    """The caller's 10 most recent investigations, newest first."""
    return history.list_investigations(user)


@router.get("/history/{investigation_id}", response_model=HistoryEntry, tags=["history"])
def get_history_entry(investigation_id: UUID, user: AuthUser = Depends(get_current_user)) -> dict:
    """One of the caller's saved investigations, with its full diagnosis."""
    entry = history.get_investigation(str(investigation_id), user)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Investigation not found.")
    return entry


@router.put("/history/{investigation_id}/feedback", status_code=status.HTTP_204_NO_CONTENT, tags=["history"])
def save_feedback(
    investigation_id: UUID,
    request: FeedbackRequest,
    user: AuthUser = Depends(get_current_user),
) -> None:
    """Rate one of the caller's saved diagnoses."""
    if "note" in request.model_fields_set:
        saved = history.save_feedback(str(investigation_id), user, request.rating, request.note)
    else:
        saved = history.save_rating(str(investigation_id), user, request.rating)
    if not saved:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Investigation not found.")
