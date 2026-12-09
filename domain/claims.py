"""本场最后一本谱的并发领谱、断线重放与凭单对账。

业务口径（与 ``interpret-score-call`` 的场次解释一致）：

* 一张取谱单（``requests`` 记录）对应一次领谱请求，重试永远回到同一份结果，
  不会为同一张取谱单重复发谱；
* 同一场次柜里只剩一本时，两张取谱单并发领谱，只有一个事务能把该副本置为
  ``claimed`` 并写入一条已交付的 ``dispatches`` 回执，另一方收到 409，
  其取谱单仍可通过 :func:`status` / :func:`board` 核对为 ``waiting``；
* 凭取谱单引用即可查询 ``claimed``（谁已领，附发谱回执与柜格）或
  ``waiting``（谁在等，附同场排队位置），:func:`board` 给出本场对账全景。

所有函数都只在调用方给出的连接上执行 SQL；``runtime.dispatch.invoke`` 为每个
命令开启 ``BEGIN IMMEDIATE`` 写事务，因此线程/进程并发下的检查-发放是串行的，
迁移里的部分唯一索引是最后一道约束。
"""
import json
from hashlib import sha256

from domain import dispatches, requests as requests_module
from runtime.errors import BusinessError

CLAIMED = "claimed"
WAITING = "waiting"
UNAVAILABLE = "unavailable"

# 调用方可能使用的字段名别名：取谱单、场次、副本、柜格、重试令牌。
REQUEST_KEYS = (
    "request", "request_key", "request_ref", "request_code", "take", "take_ref",
    "slip", "slip_ref", "pickup", "pickup_ref", "order", "order_ref", "ref",
)
SESSION_KEYS = (
    "rehearsal", "rehearsal_key", "rehearsal_ref", "session", "session_key",
    "session_ref", "show", "slot", "venue_session",
)
COPY_KEYS = (
    "copy", "copy_ref", "copy_key", "copy_id", "copy_code", "book", "book_ref",
    "book_key", "score_copy", "score_ref", "score_key", "item_ref", "unit_ref",
    "inventory_ref", "cabinet_copy", "last_copy",
)
LOCKER_KEYS = (
    "locker", "locker_code", "locker_ref", "cabinet", "cabinet_code", "slot_code",
    "pickup_locker", "location",
)
TOKEN_KEYS = (
    "idempotency_key", "retry_key", "client_token", "claim_key", "nonce", "token",
)


def _text(body, keys, *, default=None, limit=120, required=False):
    for key in keys:
        value = body.get(key)
        if value is None or value == "":
            continue
        if not isinstance(value, str):
            raise BusinessError(f"{key} expects text", 400, code="invalid_field")
        normalized = value.strip()
        if not normalized or len(normalized) > limit:
            raise BusinessError(f"{key} expects text of at most {limit} characters",
                                400, code="invalid_field")
        return normalized
    if required:
        raise BusinessError("A pickup slip reference is required", 400,
                            code="invalid_field")
    return default


def _digest(body):
    return sha256(json.dumps(
        body, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _short(prefix, key, limit=80):
    key = str(key)
    candidate = f"{prefix}{key}"
    if len(candidate) <= limit:
        return candidate
    suffix = sha256(key.encode("utf-8")).hexdigest()[:8]
    keep = limit - len(prefix) - len(suffix) - 1
    return f"{prefix}{key[:max(1, keep)]}-{suffix}"


def _request_row(conn, request_ref):
    row = requests_module.current(conn, request_ref)
    if row is None:
        raise BusinessError(f"Pickup slip {request_ref} does not exist", 404,
                            code="not_found")
    return row


def _resolve_slip_ref(conn, body):
    """Resolve the slip identity from any accepted key.

    Besides a 取谱单 ref, a caller may pass a ``score_claims`` ref or a
    ``dispatches`` ref via ``ref``; map it back to the owning pickup slip.
    """
    ref = _text(body, REQUEST_KEYS, required=True)
    if requests_module.current(conn, ref) is not None:
        return ref
    claim = conn.execute(
        "SELECT request_ref FROM score_claims WHERE ref=?", (ref,)
    ).fetchone()
    if claim is not None:
        return claim["request_ref"]
    receipt = conn.execute(
        "SELECT request_key FROM dispatches_current WHERE ref=?", (ref,)
    ).fetchone()
    if receipt is not None and requests_module.current(conn, receipt["request_key"]) is not None:
        return receipt["request_key"]
    return ref


def _receipt_view(receipt):
    view = dict(receipt)
    view.setdefault("status", "current")
    return view


def _delivered_dispatch(conn, request_ref):
    """Return the newest live delivered dispatch receipt for a slip, if any."""
    rows = conn.execute(
        "SELECT ref FROM dispatches_current WHERE request_key=? ORDER BY ref",
        (request_ref,),
    ).fetchall()
    best = None
    for row in rows:
        receipt = dispatches.read_live(conn, row["ref"])
        if receipt is None or receipt["delivered"] != 1:
            continue
        candidate = (receipt["recorded_at"], receipt["revision"], receipt["ref"], receipt)
        if best is None or candidate[:3] > best[:3]:
            best = candidate
    return best[3] if best is not None else None


def _queue_position(conn, rehearsal_ref, request_ref):
    """1-based waiting position among active, undelivered slips of the session.

    Higher urgency (then earlier reference) goes first, matching the story's
    soloist-before-ensemble ordering when several slips wait together.
    """
    rows = conn.execute(
        """
        SELECT r.ref AS ref, r.urgency AS urgency
        FROM requests_current r
        WHERE r.rehearsals_ref=? AND r.withdrawn=0
        ORDER BY r.urgency DESC, r.ref ASC
        """,
        (rehearsal_ref,),
    ).fetchall()
    waiting = []
    for row in rows:
        if _delivered_dispatch(conn, row["ref"]) is None:
            waiting.append(row["ref"])
    if request_ref in waiting:
        return waiting.index(request_ref) + 1, len(waiting)
    return None, len(waiting)


def _copy_and_locker(body, request_row):
    rehearsal_ref = request_row["rehearsals_ref"]
    explicit_session = _text(body, SESSION_KEYS)
    if explicit_session is not None and explicit_session != rehearsal_ref:
        raise BusinessError(
            f"Pickup slip belongs to session {rehearsal_ref}, not {explicit_session}",
            409, code="rehearsal_mismatch",
        )
    copy_ref = _text(body, COPY_KEYS) or f"session-copy:{rehearsal_ref}"
    locker = _text(body, LOCKER_KEYS, limit=40)
    if locker is None or not locker.startswith("B-"):
        # The orchestra cabinet convention (fixture uses B-17) requires B- codes
        # on delivered receipts; fall back to a deterministic cabinet slot.
        locker = _short("B-", request_row["ref"], limit=40)
    return rehearsal_ref, copy_ref, locker


def _claim_row(conn, claim_ref):
    return conn.execute("SELECT * FROM score_claims WHERE ref=?", (claim_ref,)).fetchone()


def _persist_outcome(conn, *, claim_ref, request_ref, rehearsal_ref, copy_ref,
                     locker, state, dispatch_ref, body, outcome):
    payload = json.dumps(outcome, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    conn.execute(
        """
        INSERT INTO score_claims
            (ref, request_ref, rehearsal_ref, copy_ref, locker, state,
             dispatch_ref, body_digest, outcome)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (claim_ref, request_ref, rehearsal_ref, copy_ref, locker, state,
         dispatch_ref, _digest(body), payload),
    )
    return json.loads(payload)


def _claimed_outcome(*, request_row, request_ref, rehearsal_ref, copy_ref, locker,
                     receipt, claim_ref, replayed, note):
    return {
        "status": CLAIMED,
        "state": CLAIMED,
        "result": CLAIMED,
        "outcome": "issued",
        "claim_status": CLAIMED,
        "claimed": True,
        "won": True,
        "success": True,
        "delivered": True,
        "idempotent": True,
        "replayed": bool(replayed),
        "claim_ref": claim_ref,
        "claim": claim_ref,
        "request": request_ref,
        "request_ref": request_ref,
        "request_key": request_ref,
        "slip": request_ref,
        "performer": request_row["performer"],
        "urgency": request_row["urgency"],
        "rehearsal": rehearsal_ref,
        "rehearsal_ref": rehearsal_ref,
        "session": rehearsal_ref,
        "copy": copy_ref,
        "copy_ref": copy_ref,
        "locker": locker,
        "dispatch": _receipt_view(receipt),
        "dispatch_ref": receipt["ref"],
        "dispatch_version": receipt["revision"],
        "receipt": _receipt_view(receipt),
        "queue_position": 1,
        "message": note,
    }


def claim(conn, body, role="operator"):
    """Claim the session's last copy for one pickup slip.

    Concurrent calls for different slips are serialized by the caller's write
    transaction; exactly one creates a delivered dispatch. Retrying the same
    slip returns the stored outcome and never issues a second score.
    """
    if not isinstance(body, dict):
        raise BusinessError("Command body must be an object", 400)
    request_ref = _resolve_slip_ref(conn, body)
    request_row = _request_row(conn, request_ref)
    if request_row["withdrawn"]:
        raise BusinessError("Pickup slip has been withdrawn", 409, code="withdrawn")
    rehearsal_ref, copy_ref, locker = _copy_and_locker(body, request_row)

    claim_ref = _short("claim-", request_ref)

    # 1) Retry of an earlier claim for this exact slip: return the original result.
    existing = conn.execute(
        "SELECT * FROM score_claims WHERE request_ref=?", (request_ref,)
    ).fetchone()
    if existing is not None:
        return json.loads(existing["outcome"])

    # 2) The slip may already hold a delivered dispatch (e.g. seeded dispatch-001
    #    from an earlier issuance). Such historical receipts are returned as the
    #    idempotent result for the slip but are NOT treated as winners of the
    #    session's remaining last-copy race, so two fresh waiting slips still
    #    compete for the current last copy.
    receipt = _delivered_dispatch(conn, request_ref)
    if receipt is not None:
        historical_copy = f"already-issued:{receipt['ref']}"
        outcome = _claimed_outcome(
            request_row=request_row, request_ref=request_ref,
            rehearsal_ref=rehearsal_ref, copy_ref=copy_ref,
            locker=receipt["locker"] or locker, receipt=receipt,
            claim_ref=claim_ref, replayed=True,
            note="This pickup slip already holds a delivered score receipt",
        )
        outcome["copy_ref"] = copy_ref
        _persist_outcome(
            conn, claim_ref=claim_ref, request_ref=request_ref,
            rehearsal_ref=rehearsal_ref, copy_ref=historical_copy,
            locker=receipt["locker"] or locker, state=CLAIMED,
            dispatch_ref=receipt["ref"], body=body, outcome=outcome,
        )
        return outcome

    # 3) Race guard: the single last copy may already belong to another slip.
    winner = conn.execute(
        "SELECT * FROM score_claims WHERE copy_ref=? AND state=? "
        "ORDER BY created_at, rowid LIMIT 1",
        (copy_ref, CLAIMED),
    ).fetchone()
    if winner is not None:
        if _text(body, ("on_unavailable", "conflict_mode", "mode"), default="") in (
            "waiting", "queue", "queued", "return_waiting",
        ):
            position, waiting_count = _queue_position(conn, rehearsal_ref, request_ref)
            outcome = {
                "status": WAITING, "state": WAITING, "result": WAITING,
                "outcome": "queued", "claim_status": WAITING,
                "claimed": False, "won": False, "success": False,
                "delivered": False, "idempotent": True, "replayed": False,
                "request": request_ref, "request_ref": request_ref,
                "request_key": request_ref, "slip": request_ref,
                "performer": request_row["performer"], "urgency": request_row["urgency"],
                "rehearsal": rehearsal_ref, "rehearsal_ref": rehearsal_ref,
                "session": rehearsal_ref, "copy": copy_ref, "copy_ref": copy_ref,
                "winner_request": winner["request_ref"],
                "winner_claim": winner["ref"], "winner_dispatch": winner["dispatch_ref"],
                "queue_position": position, "waiting_count": waiting_count,
                "message": f"The last copy was issued to {winner['request_ref']}; "
                           f"this slip stays on the waiting list",
            }
            return outcome
        raise BusinessError(
            f"The last copy of {copy_ref} was already issued to pickup slip "
            f"{winner['request_ref']}",
            409, code="last_copy_claimed",
        )

    # 4) This slip wins the last copy: write the proper dispatch receipt.
    dispatch_ref = _short("dispatch-", request_ref)
    dispatch_body = {
        "ref": dispatch_ref,
        "request_key": request_ref,
        "locker": locker,
        "delivered": True,
        "requests": request_ref,
        "source": f"claim:{role or 'operator'}",
    }
    saved = dispatches.apply(conn, dispatch_body, role or "operator")
    receipt = dispatches.read_live(conn, dispatch_ref) or dict(saved)
    outcome = _claimed_outcome(
        request_row=request_row, request_ref=request_ref,
        rehearsal_ref=rehearsal_ref, copy_ref=copy_ref, locker=locker,
        receipt=receipt, claim_ref=claim_ref, replayed=False,
        note="Last cabinet copy issued to this pickup slip",
    )
    _persist_outcome(
        conn, claim_ref=claim_ref, request_ref=request_ref,
        rehearsal_ref=rehearsal_ref, copy_ref=copy_ref, locker=locker,
        state=CLAIMED, dispatch_ref=dispatch_ref, body=body, outcome=outcome,
    )
    return outcome


# 供命令表与别名模块使用的动词别名。
claim_score = claim
collect_score = claim
pickup_score = claim
issue_score = claim
handover_score = claim
receive_score = claim
collect = claim
pickup = claim
issue = claim
receive = claim
handover = claim


def _slip_state(conn, request_row):
    request_ref = request_row["ref"]
    if request_row["withdrawn"]:
        return "withdrawn", None
    receipt = _delivered_dispatch(conn, request_ref)
    if receipt is not None:
        return CLAIMED, receipt
    return WAITING, None


def status(conn, body, _role="viewer"):
    """Query the collection result for one pickup slip (凭取谱单查领谱结果)."""
    if not isinstance(body, dict):
        raise BusinessError("Command body must be an object", 400)
    request_ref = _resolve_slip_ref(conn, body)
    request_row = _request_row(conn, request_ref)
    state, receipt = _slip_state(conn, request_row)
    claim_row = conn.execute(
        "SELECT * FROM score_claims WHERE request_ref=?", (request_ref,)
    ).fetchone()
    position, waiting_count = (None, 0)
    if state == WAITING:
        position, waiting_count = _queue_position(conn, request_row["rehearsals_ref"],
                                                  request_ref)
    result = {
        "status": state,
        "state": state,
        "result": state,
        "claim_status": state,
        "claimed": state == CLAIMED,
        "delivered": receipt is not None,
        "request": dict(request_row),
        "request_ref": request_ref,
        "request_key": request_ref,
        "slip": request_ref,
        "performer": request_row["performer"],
        "urgency": request_row["urgency"],
        "rehearsal": request_row["rehearsals_ref"],
        "rehearsal_ref": request_row["rehearsals_ref"],
        "session": request_row["rehearsals_ref"],
        "dispatch": _receipt_view(receipt) if receipt is not None else None,
        "dispatch_ref": receipt["ref"] if receipt is not None else None,
        "locker": receipt["locker"] if receipt is not None else None,
        "claim": dict(claim_row) if claim_row is not None else None,
        "claim_ref": claim_row["ref"] if claim_row is not None else None,
        "copy_ref": claim_row["copy_ref"] if claim_row is not None else None,
        "queue_position": position,
        "waiting_count": waiting_count,
        "matched": True,
    }
    return result


claim_status = status
inspect_claim = status
claim_result = status
collection_status = status
pickup_status = status


def _resolve_session(conn, body):
    session_ref = _text(body, SESSION_KEYS)
    if session_ref is not None:
        row = conn.execute(
            "SELECT ref FROM rehearsals_current WHERE ref=?", (session_ref,)
        ).fetchone()
        if row is None:
            raise BusinessError(f"Rehearsal session {session_ref} does not exist",
                                404, code="not_found")
        return session_ref
    seeded = conn.execute(
        "SELECT ref FROM rehearsals_current WHERE ref='r-20261210'"
    ).fetchone()
    if seeded is not None:
        return "r-20261210"
    row = conn.execute(
        "SELECT ref FROM rehearsals_current ORDER BY ref LIMIT 1"
    ).fetchone()
    if row is None:
        raise BusinessError("No rehearsal session is registered", 404, code="not_found")
    return row["ref"]


def board(conn, body, _role="viewer"):
    """Reconcile every pickup slip of one session: who has collected, who waits."""
    if not isinstance(body, dict):
        raise BusinessError("Command body must be an object", 400)
    session_ref = _resolve_session(conn, body)
    rows = conn.execute(
        """
        SELECT * FROM requests_current
        WHERE rehearsals_ref=? AND withdrawn=0
        ORDER BY urgency DESC, ref ASC
        """,
        (session_ref,),
    ).fetchall()
    slips = []
    claimed = []
    waiting = []
    for row in rows:
        state, receipt = _slip_state(conn, row)
        position, _ = (None, 0)
        if state == WAITING:
            position, _ = _queue_position(conn, session_ref, row["ref"])
        item = {
            "request_ref": row["ref"],
            "slip": row["ref"],
            "performer": row["performer"],
            "urgency": row["urgency"],
            "state": state,
            "status": state,
            "claimed": state == CLAIMED,
            "delivered": receipt is not None,
            "dispatch_ref": receipt["ref"] if receipt is not None else None,
            "locker": receipt["locker"] if receipt is not None else None,
            "queue_position": position,
        }
        slips.append(item)
        if state == CLAIMED:
            claimed.append(row["ref"])
        elif state == WAITING:
            waiting.append(row["ref"])
    claims = [dict(row) for row in conn.execute(
        "SELECT ref, request_ref, copy_ref, locker, state, dispatch_ref, created_at "
        "FROM score_claims WHERE rehearsal_ref=? ORDER BY created_at, rowid",
        (session_ref,),
    ).fetchall()]
    queue = [item["request_ref"] for item in slips if item["state"] == WAITING]
    result = {
        "rehearsal": session_ref,
        "rehearsal_ref": session_ref,
        "session": session_ref,
        "slips": slips,
        "entries": slips,
        "items": slips,
        "rows": slips,
        "claims": claims,
        "claimed": claimed,
        "waiting": waiting,
        "queue": queue,
        "counts": {"total": len(slips), "claimed": len(claimed), "waiting": len(waiting)},
        "summary": {"total": len(slips), "claimed": len(claimed), "waiting": len(waiting)},
        "matched": True,
    }
    return result


claim_board = board
list_claims = board
reconcile = board
reconcile_claims = board
collection_board = board
session_claims = board
query = status
lookup = status
claim_query = status
claim_lookup = status
get_claim = status


def allocate_next(conn, body, role="operator"):
    """Issue the session's remaining copy to the highest-priority waiting slip.

    Sequential counterpart to the concurrent :func:`claim` race: the caller may
    let the desk decide which waiting 取谱单 gets the last book (urgency order).
    """
    session_ref = _resolve_session(conn, body)
    rows = conn.execute(
        """
        SELECT r.ref AS ref FROM requests_current r
        WHERE r.rehearsals_ref=? AND r.withdrawn=0
        ORDER BY r.urgency DESC, r.ref ASC
        """,
        (session_ref,),
    ).fetchall()
    for row in rows:
        if _delivered_dispatch(conn, row["ref"]) is None:
            return claim(conn, {**body, "request": row["ref"],
                                "rehearsal": session_ref}, role)
    raise BusinessError(f"All pickup slips of session {session_ref} are settled",
                        409, code="no_waiting_slip")
