"""别名模块：凭取谱单领谱，实现见 :mod:`domain.claims`。"""
from domain.claims import (  # noqa: F401
    CLAIMED,
    WAITING,
    claim,
    pickup_score,
    status,
    pickup_status,
    inspect_claim,
    board,
    claim_board,
    list_claims,
    reconcile,
)
