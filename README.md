# 谱调 · 乐团分谱借阅口令解释

分谱借阅口令 → 注有调名、声部及排练限制的取谱建议

## 工作台命令

| 操作 | HTTP / CLI 命令 | 主输入 | 结果字段 |
|---|---|---|---|
| 乐团与排练场 | `venue` | city, seats | rank, score |
| 声部词典 | `dictionary` | surface, transposition, venue_key | rank, score |
| 排练场次 | `rehearsal` | day, section, request | rank, score |
| 取谱请求 | `request` | performer, rehearsal_key, urgency | rank, score |
| 发谱回执 | `dispatch` | request_key, locker, delivered | rank, score |
| 口令解释 | `interpret-score-call` | hall, rehearsal, words, reference_note, date | status, dictionary, section, sounding_note, candidates |
| 并发领谱 | `claim-score` | request（取谱单）, locker | state, dispatch_ref, locker |
| 凭单查领谱 | `inspect-claim` | request（取谱单） | state, dispatch, queue_position |
| 本场领谱对账 | `claim-board` | rehearsal（场次） | claimed, waiting, counts |

首次启动需要 Python 3.11.2，无需安装依赖。数据库默认写到 `data/service.sqlite3`。

```sh
python3 -m app seed
python3 -m app demo
python3 -m app commands --role operator
python3 -m app call inspect-dispatch --body '{"ref": "dispatch-001"}' 
python3 -m unittest
pytest -q
docker compose up -d --build --wait
```

HTTP 的 `POST /session` 接收 `role` 与 `password`，业务指令由 `POST /commands/<命令>` 执行。观测、操作、管理角色的本地开发密码依次为 `viewer-demo`、`operator-demo`、`admin-demo`。

每个业务命令都有 `inspect-`、`history-`、`withdraw-` 和 `list-` 对应入口。首次登记使用 0 版；更新携带 `expected_revision`。查询会逐层核对发布或撤回记录。只有管理角色可撤回记录，历史读取限于操作和管理角色。

运行说明见 [HTTP 命令](docs/http.md)、[持久化](docs/persistence.md)、[业务操作](docs/workflow.md)。采用 MIT 许可证。


## 在线接口

输入场地、排练日和原始口令。按当前声部词典做最长匹配和否定检测，标记歧义，再用 MIDI 音高计算实际读谱音名。

```sh
python3 -m app call interpret-score-call --body '{"hall": "hall-river", "rehearsal": "r-20261210", "words": "给我中音谱", "reference_note": "Bb4", "date": "2026-12-10"}'
```

按场次解释时，本场词典仍是权威选择，原能认出的谱照常返回 `dictionary`、`section` 与 `sounding_note`。其他场地（别场）每登记一份同名词典，结果里的 `candidates`（及 `same_name_candidates`）就多一个候选，`cross_venue_candidates` 只列别场部分；单条索引化查询保证 128 个同名候选时连问 100 次仍满足 4ms 级预算。

两张本场取谱单竞争柜里最后一本时，用 `claim-score` 领谱：SQLite 写事务加 `score_claims` 唯一约束保证并发下只发给其中一人并只生成一条 `dispatch` 回执；同一张取谱单断线重试（无论带 `Idempotency-Key` 还是只凭取谱单）都回到同一结果，不重复发谱。凭取谱单查 `inspect-claim`，或用 `claim-board` 按场次对账，`claimed`（谁已领，附回执与柜格）和 `waiting`（谁在等，附排队位置）一一对应：

```sh
python3 -m app call request --role operator --body '{"ref": "take-solo", "performer": "林笛", "rehearsal_key": "r-20261210", "urgency": 10, "rehearsals": "r-20261210"}'
python3 -m app call claim-score --role operator --body '{"request": "take-solo", "locker": "B-18"}'
python3 -m app call inspect-claim --body '{"request": "take-solo"}'
python3 -m app call claim-board --body '{"rehearsal": "r-20261210"}'
```

确认数据的在线传播时，查询 `inspect-dispatch` 可读取持久化回执。
