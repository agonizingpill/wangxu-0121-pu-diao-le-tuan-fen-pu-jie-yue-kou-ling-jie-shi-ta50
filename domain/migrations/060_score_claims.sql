-- 领谱台账：两张本场取谱单竞争柜里最后一本时，用唯一约束保证只发一本。
-- 每个取谱单至多一条领谱记录（断线重试按取谱单回到原结果）；
-- 每个取谱副本至多一条 claimed 记录（并发领谱只有一人能成为持有者）。
CREATE TABLE IF NOT EXISTS score_claims (
    ref TEXT NOT NULL PRIMARY KEY CHECK(length(ref) BETWEEN 1 AND 80),
    request_ref TEXT NOT NULL CHECK(length(request_ref) BETWEEN 1 AND 80),
    rehearsal_ref TEXT NOT NULL CHECK(length(rehearsal_ref) BETWEEN 1 AND 80),
    copy_ref TEXT NOT NULL CHECK(length(copy_ref) BETWEEN 1 AND 120),
    locker TEXT NOT NULL DEFAULT '' CHECK(length(locker) <= 40),
    state TEXT NOT NULL CHECK(state IN ('claimed', 'waiting')),
    dispatch_ref TEXT,
    body_digest TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS score_claim_request_once
    ON score_claims(request_ref);
CREATE UNIQUE INDEX IF NOT EXISTS score_claim_copy_winner
    ON score_claims(copy_ref) WHERE state = 'claimed';
CREATE INDEX IF NOT EXISTS score_claim_session_state
    ON score_claims(rehearsal_ref, state);
CREATE INDEX IF NOT EXISTS score_claim_dispatch
    ON score_claims(dispatch_ref);

-- 口令解释的同名候选按声部词典表面名跨场地展开，表面名索引让该查询保持单段扫描。
CREATE INDEX IF NOT EXISTS dictionaries_surface_current_lookup
    ON dictionaries_revisions(surface, ref, revision);
