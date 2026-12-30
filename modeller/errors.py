"""Modeller errors. They derive from SLAI's shared ``AppError`` family like Profiler's, so the HTTP layer reports them with the usual envelope.

``ModellerError`` means "refused, the model is exactly as it was"; ``details`` carries diagnostics a person can act on (which feature, which reference, which
parameter). The others are kinds of it, so whoever handles a refusal handles them all, and each keeps its own status and code through ``Session.run``. ``ModellerUnavailable`` is a capability that this installation does not have (a missing optional package): it says which one and never falls back."""
from __future__ import annotations

from ...tools.errors import BadRequest, Conflict, NotFound


class ModellerError(BadRequest):
    code = "modeller_error"


class ModellerConflict(ModellerError, Conflict):
    """A stale revision, or constraints that cannot all hold. ``details`` names what conflicts."""
    status, code = Conflict.status, "modeller_conflict"


class ModellerNotFound(ModellerError, NotFound):
    status, code = NotFound.status, "modeller_not_found"


class ModellerUnavailable(ModellerError):
    """The operation needs something this installation does not have. Nothing was changed and nothing was approximated instead."""
    code = "modeller_unavailable"
