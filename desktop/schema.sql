PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS batches(
    uid TEXT PRIMARY KEY, session TEXT NOT NULL, at REAL NOT NULL,
    selected TEXT NOT NULL, requested TEXT NOT NULL, reported TEXT NOT NULL,
    source TEXT NOT NULL, status TEXT NOT NULL, category TEXT NOT NULL,
    tokens INTEGER NOT NULL, batch REAL
);
CREATE INDEX IF NOT EXISTS by_time ON batches(at DESC);
CREATE INDEX IF NOT EXISTS by_session ON batches(session, at DESC);
CREATE INDEX IF NOT EXISTS by_issues ON batches(at DESC) WHERE category IN ('diff','unknown');
-- Keep the legacy index so upgrades can exclude previously synced data without deleting it.
CREATE TABLE IF NOT EXISTS remote_sessions(session TEXT PRIMARY KEY, device TEXT NOT NULL);
-- Keep only the fact that this session had a non-default route at observation.
CREATE TABLE IF NOT EXISTS inferred_routes(
    session TEXT PRIMARY KEY, indexed INTEGER NOT NULL, seen REAL NOT NULL
) WITHOUT ROWID;
CREATE VIEW IF NOT EXISTS local_batches AS
    SELECT rowid AS seq,* FROM batches
    WHERE NOT EXISTS (SELECT 1 FROM remote_sessions WHERE session=batches.session);
CREATE TABLE IF NOT EXISTS efforts(
    uid TEXT PRIMARY KEY REFERENCES batches(uid) ON DELETE CASCADE, effort TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounting(
    uid TEXT PRIMARY KEY REFERENCES batches(uid) ON DELETE CASCADE,
    inputs INTEGER NOT NULL, cached INTEGER NOT NULL, writes INTEGER NOT NULL
);
-- Separate from local audit evidence and from the retired shared-folder imports.
CREATE TABLE IF NOT EXISTS paired_batches(
    uid TEXT PRIMARY KEY, session TEXT NOT NULL, device TEXT NOT NULL, at REAL NOT NULL,
    selected TEXT NOT NULL, requested TEXT NOT NULL, tokens INTEGER NOT NULL, batch REAL,
    inputs INTEGER, cached INTEGER, writes INTEGER, evidence TEXT NOT NULL, stamp TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS paired_time ON paired_batches(at DESC);
CREATE INDEX IF NOT EXISTS paired_session ON paired_batches(session,at DESC);
CREATE INDEX IF NOT EXISTS paired_stamp ON paired_batches(stamp,evidence);
CREATE TABLE IF NOT EXISTS paired_turns(
    uid TEXT PRIMARY KEY REFERENCES paired_batches(uid) ON DELETE CASCADE, turn TEXT NOT NULL
) WITHOUT ROWID;
CREATE VIEW IF NOT EXISTS measured_batches AS
    SELECT b.*,a.inputs,a.cached,a.writes,NULL AS device
    FROM local_batches b LEFT JOIN accounting a USING(uid)
 UNION ALL
    SELECT -p.rowid AS seq,p.uid,p.session,p.at,p.selected,p.requested,
           '未采集' AS reported,'' AS source,'未采集' AS status,'missing' AS category,
           p.tokens,p.batch,p.inputs,p.cached,p.writes,p.device
    FROM paired_batches p
    WHERE NOT EXISTS (SELECT 1 FROM local_batches WHERE uid=p.uid)
      AND (EXISTS (SELECT 1 FROM remote_sessions WHERE session=p.session)
           OR NOT EXISTS (SELECT 1 FROM batches WHERE session=p.session))
;

CREATE TABLE IF NOT EXISTS weekly_usage(
    start REAL PRIMARY KEY, end REAL NOT NULL, reset REAL NOT NULL,
    last REAL NOT NULL, early INTEGER NOT NULL, partial INTEGER NOT NULL,
    count INTEGER NOT NULL, tokens INTEGER NOT NULL, accounted INTEGER NOT NULL,
    inputs INTEGER, cached INTEGER, writes INTEGER, priced INTEGER NOT NULL, usd REAL
);
CREATE TABLE IF NOT EXISTS weekly_days(start REAL PRIMARY KEY, usageDays INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS weekly_unused(
    start REAL PRIMARY KEY, end REAL NOT NULL, remainingReportedAt REAL NOT NULL,
    remainingAtReset REAL NOT NULL CHECK(remainingAtReset BETWEEN 0 AND 100)
);
CREATE VIEW IF NOT EXISTS weekly_summary AS
    SELECT * FROM weekly_usage LEFT JOIN weekly_unused USING(start,end);

CREATE TABLE IF NOT EXISTS usage_days(
    day TEXT PRIMARY KEY, count INTEGER NOT NULL, tokens INTEGER NOT NULL,
    accounted INTEGER NOT NULL, inputs INTEGER, cached INTEGER, writes INTEGER,
    priced INTEGER NOT NULL, nano INTEGER, credit_units INTEGER, partial INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS subscription_preferences(
    id INTEGER PRIMARY KEY CHECK(id=1), anchor INTEGER NOT NULL CHECK(anchor BETWEEN 1 AND 31)
);
