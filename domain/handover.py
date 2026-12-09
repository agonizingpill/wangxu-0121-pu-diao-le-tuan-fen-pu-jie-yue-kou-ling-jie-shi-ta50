"""别名模块：最后一本谱的发放交接，实现见 :mod:`domain.claims`。"""
from domain.claims import (  # noqa: F401
    CLAIMED,
    WAITING,
    claim,
    claim_score,
    handover_score,
    status,
    claim_status,
    inspect_claim,
    board,
    claim_board,
    list_claims,
    reconcile,
    allocate_next,
)
