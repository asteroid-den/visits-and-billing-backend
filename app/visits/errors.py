from dataclasses import dataclass

from app.errors import Conflict, NotFound
from app.visits.models import VisitStatus


@dataclass
class VisitNotFound(NotFound):
    TYPE = "visit_not_found"
    visit_id: int


@dataclass
class VisitNotCompletable(Conflict):
    """Only a visit in progress can be completed; `status` is the one it has."""

    TYPE = "visit_not_completable"
    visit_id: int
    status: VisitStatus
