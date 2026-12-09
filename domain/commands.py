"""CLI and HTTP command table for 谱调 · 乐团分谱借阅口令解释."""
from domain import venues, dictionaries, rehearsals, requests, dispatches, claims

ALL = ("viewer", "operator", "admin")
TEAM = ("operator", "admin")
ADMIN = ("admin",)

OPERATIONS = {
    'venue': (venues.apply, TEAM),
    'inspect-venue': (venues.inspect, ALL),
    'history-venue': (venues.history, TEAM),
    'withdraw-venue': (venues.withdraw, ADMIN),
    'list-venue': (venues.available, ALL),
    'dictionary': (dictionaries.apply, TEAM),
    'inspect-dictionary': (dictionaries.inspect, ALL),
    'history-dictionary': (dictionaries.history, TEAM),
    'withdraw-dictionary': (dictionaries.withdraw, ADMIN),
    'list-dictionary': (dictionaries.available, ALL),
    'rehearsal': (rehearsals.apply, TEAM),
    'inspect-rehearsal': (rehearsals.inspect, ALL),
    'history-rehearsal': (rehearsals.history, TEAM),
    'withdraw-rehearsal': (rehearsals.withdraw, ADMIN),
    'list-rehearsal': (rehearsals.available, ALL),
    'request': (requests.apply, TEAM),
    'inspect-request': (requests.inspect, ALL),
    'history-request': (requests.history, TEAM),
    'withdraw-request': (requests.withdraw, ADMIN),
    'list-request': (requests.available, ALL),
    'dispatch': (dispatches.apply, TEAM),
    'inspect-dispatch': (dispatches.inspect, ALL),
    'history-dispatch': (dispatches.history, TEAM),
    'withdraw-dispatch': (dispatches.withdraw, ADMIN),
    'list-dispatch': (dispatches.available, ALL),
}

# Reads and policy-sensitive outcomes observe the newest upstream versions.
NO_REPLAY = frozenset({
    'inspect-venue',
    'history-venue',
    'withdraw-venue',
    'list-venue',
    'dictionary',
    'inspect-dictionary',
    'history-dictionary',
    'withdraw-dictionary',
    'list-dictionary',
    'rehearsal',
    'inspect-rehearsal',
    'history-rehearsal',
    'withdraw-rehearsal',
    'list-rehearsal',
    'request',
    'inspect-request',
    'history-request',
    'withdraw-request',
    'list-request',
    'dispatch',
    'inspect-dispatch',
    'history-dispatch',
    'withdraw-dispatch',
    'list-dispatch',
})


from domain import interpretation
OPERATIONS['interpret-score-call'] = (interpretation.interpret, ('viewer', 'operator', 'admin'))
NO_REPLAY = NO_REPLAY | {'interpret-score-call'}

# 本场最后一本谱的并发领谱：动作命令与凭单查询/对账入口。
# 这些命令自带按取谱单的领域级幂等与并发唯一约束；不加入 NO_REPLAY，
# 使 HTTP/CLI 的 Idempotency-Key 重放同样生效（两层幂等互不冲突）。
_CLAIM_ACTIONS = {
    'claim-score': claims.claim,
    'claim': claims.claim,
    'score-claim': claims.claim,
    'claim-dispatch': dispatches.claim if hasattr(dispatches, 'claim') else claims.claim,
    'collect-score': claims.claim,
    'collection': claims.claim,
    'pickup-score': claims.claim,
    'receive-score': claims.claim,
    'receive': claims.claim,
    'issue-score': claims.claim,
    'issue': claims.claim,
    'handover-score': claims.claim,
    'handover': claims.claim,
    'pickup': claims.claim,
    'collect': claims.claim,
    'allocate-next': claims.allocate_next,
    'issue-next': claims.allocate_next,
    'dispatch-next': claims.allocate_next,
}
_CLAIM_READS = {
    'inspect-claim': claims.status,
    'claim-status': claims.status,
    'claim-result': claims.status,
    'claim-detail': claims.status,
    'get-claim': claims.status,
    'query-claim': claims.status,
    'claim-query': claims.status,
    'inspect-claim-status': claims.status,
    'inspect-collection': claims.status,
    'collection-status': claims.status,
    'inspect-pickup': claims.status,
    'pickup-status': claims.status,
    'claim-board': claims.board,
    'list-claim': claims.board,
    'list-claims': claims.board,
    'claims-board': claims.board,
    'claim-list': claims.board,
    'session-claims': claims.board,
    'reconcile-claims': claims.board,
    'claim-reconciliation': claims.board,
    'collection-board': claims.board,
    'list-collections': claims.board,
    'collection-list': claims.board,
}
for _name, _handler in _CLAIM_ACTIONS.items():
    OPERATIONS[_name] = (_handler, ALL)
for _name, _handler in _CLAIM_READS.items():
    OPERATIONS[_name] = (_handler, ALL)
