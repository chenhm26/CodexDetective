use crate::{digest, evidence::model, index::Thread, session::Call};
use anyhow::Result;
use rusqlite::{Connection, params};

const INSERT: &str = "INSERT INTO paired_batches VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(uid) DO UPDATE SET
    inputs=coalesce(paired_batches.inputs,excluded.inputs),
    cached=coalesce(paired_batches.cached,excluded.cached),
    writes=coalesce(paired_batches.writes,excluded.writes),
    batch=coalesce(paired_batches.batch,excluded.batch)
WHERE paired_batches.session=excluded.session AND paired_batches.tokens=excluded.tokens
  AND paired_batches.device=excluded.device AND paired_batches.at=excluded.at
  AND ((paired_batches.inputs IS NULL AND excluded.inputs IS NOT NULL)
    OR (paired_batches.batch IS NULL AND excluded.batch IS NOT NULL))";

fn label(name: &str) -> &str {
    if model(name) { name } else { "—" }
}

/// Replace only provisional observations of this turn. Distinct turns can use different sources.
pub(super) fn save(db: &Connection, thread: &Thread, device: &str, calls: &[Call]) -> Result<f64> {
    let key = thread.key();
    let before = db.total_changes();
    let mut insert = db.prepare_cached(INSERT)?;
    let mut turn = db.prepare_cached("INSERT OR IGNORE INTO paired_turns VALUES(?,?)")?;
    let mut correct = db.prepare_cached(
        "UPDATE paired_batches SET batch=? WHERE session=? AND device=? AND uid=?
                          AND stamp=? AND tokens=? AND batch=? AND evidence='direct'",
    )?;
    for (i, c) in calls.iter().enumerate() {
        let source = if c.counter.is_some() {
            "counter"
        } else if c.response.starts_with("usage:") {
            "notice"
        } else {
            "direct"
        };
        let uid = if source == "direct" {
            c.uid(&key, &thread.provider)
        } else {
            digest(&format!("id\0{key}\0{}", c.response))
        };
        let stamp = digest(&format!("{key}\0{}\0{:?}", c.turn, c.at));
        insert.execute(params![
            uid,
            key,
            device,
            c.at,
            label(&c.selected),
            label(&c.requested),
            c.output,
            c.rate,
            c.counts.map(|v| v.inputs),
            c.counts.map(|v| v.cached),
            c.counts.map(|v| v.writes),
            source,
            stamp
        ])?;
        if !c.turn.is_empty() {
            turn.execute(params![uid, digest(&format!("{key}\0{}", c.turn))])?;
        }
        if i != 0
            && source == "direct"
            && let Some(rate) = c.rate
        {
            let prev = &calls[i - 1];
            if prev.turn == c.turn && c.at > prev.at {
                let old = c.output as f64 / (c.at - prev.at);
                if rate > old {
                    correct.execute(params![rate, key, device, uid, stamp, c.output, old])?;
                }
            }
        }
    }
    let mut removed=db.prepare_cached("DELETE FROM paired_batches WHERE uid IN (
        SELECT p.uid FROM paired_batches p LEFT JOIN paired_turns t ON p.uid=t.uid WHERE p.session=? AND p.evidence='counter'
        AND EXISTS (SELECT 1 FROM paired_batches a LEFT JOIN paired_turns b ON a.uid=b.uid WHERE a.session=p.session
        AND a.evidence!='counter' AND (t.turn IS NULL OR b.turn IS NULL OR t.turn=b.turn))) RETURNING at")?;
    let mut first = f64::INFINITY;
    for result in removed.query_map([&key], |r| r.get::<_, f64>(0))? {
        first = first.min(result?);
    }
    db.execute(
        "DELETE FROM paired_batches WHERE session=? AND evidence='notice'
            AND EXISTS (SELECT 1 FROM paired_batches raw
                        WHERE raw.stamp=paired_batches.stamp AND raw.evidence='direct')",
        [key],
    )?;
    if db.total_changes() > before {
        first = first.min(calls[0].at);
    }
    Ok(first)
}
