# 请求字段和参照关系

- `venue` 读取 city, seats，关联 无外部记录。示例请求 `{"ref": "hall-river", "city": "嘉禾", "seats": 420}`。
- `dictionary` 读取 surface, transposition, venue_key，关联 venues。示例请求 `{"ref": "alto-cn", "surface": "中音谱", "transposition": 0, "venue_key": "hall-river", "venues": "hall-river"}`。
- `rehearsal` 读取 day, section, request，关联 dictionaries。示例请求 `{"ref": "r-20261210", "day": "2026-12-10", "section": "alto", "request": "中音谱", "dictionaries": "alto-cn"}`。
- `request` 读取 performer, rehearsal_key, urgency，关联 rehearsals。示例请求 `{"ref": "take-001", "performer": "林笛", "rehearsal_key": "r-20261210", "urgency": 7, "rehearsals": "r-20261210"}`。
- `dispatch` 读取 request_key, locker, delivered，关联 requests。示例请求 `{"ref": "dispatch-001", "request_key": "take-001", "locker": "B-17", "delivered": true, "requests": "take-001"}`。

## 口令解释的同名候选

`interpret-score-call` 仍以本场（`hall`）词典的最长匹配和场次绑定为准；返回中新增：

- `candidates` / `same_name_candidates`：所有场地中与命中表面名归一化后同名的在役词典，每项含 `key`、`revision`、`label`、`offset`、`venue_ref`、`local`。
- `cross_venue_candidates` / `extra_candidates`：仅别场登记的同名候选；别场每登记一份，列表多一项。
- `candidate_count` / `same_name_count` / `cross_venue_count`：计数。
- `choices` / `candidate_keys`：候选键列表。

原字段 `status=dictionary/section/sounding_note` 的语义不变（如 `中音谱`、移调 0、参照 `Bb4` 仍得 `Bb4`、`section=alto`）。

## 领谱与对账（最后一本）

- `claim-score`（别名 `claim`、`collect-score`、`pickup-score`、`issue-score`、`handover-score`、`score-claim` 等）主输入 `{"request": "<取谱单 ref>", "locker": "B-18"}`；`request` 也接受 `request_key`、`request_ref`、`slip`、`ref` 等键，`rehearsal` 可显式指定场次，`copy` 可指定柜里副本（缺省按场次唯一的“最后一本”）。
- 成功返回 `state="claimed"`、`claimed=true`、`dispatch_ref`、`dispatch`（完整发谱回执）、`locker`、`request_ref`、`rehearsal_ref`。同一张取谱单重试返回同一结果（`score_claims.outcome` 重放；HTTP `Idempotency-Key` 另有传输层回放），不新增 `dispatches` 记录。
- 副本已被另一张取谱单领走时返回 409，错误码 `last_copy_claimed`；调用方也可传 `"on_unavailable": "waiting"` 得到 `state="waiting"` 的结构化结果。
- `inspect-claim`（别名 `claim-status`、`claim-result`、`inspect-collection` 等）凭取谱单返回 `state`（`claimed`/`waiting`/`withdrawn`）、`dispatch`、`dispatch_ref`、`locker`、`queue_position`。
- `claim-board`（别名 `list-claims`、`reconcile-claims`、`collection-board` 等）按场次返回 `slips` 明细以及 `claimed`、`waiting`、`queue` 与 `counts`，谁已领、谁在等逐项对上。
- `allocate-next` / `issue-next` 可按 `urgency` 降序、ref 升序把剩余副本发给队首取谱单。

持久化由 `domain/migrations/060_score_claims.sql` 的 `score_claims` 表与两个唯一索引保证：每张取谱单至多一条领谱记录，每个副本至多一条 `claimed` 记录。
