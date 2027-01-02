//! Compatibility layer for the original SQLite history. Never write into a Codex database.
use crate::{files, pricing};
use anyhow::{Context, Result, ensure};
use chrono::{Days, Local, NaiveDate, TimeZone};
use rusqlite::{Connection, Params, params, types::ValueRef};
use serde_json::{Value, json};
use std::path::Path;

pub const SCHEMA: &str = include_str!("../schema.sql");

pub fn date(at: f64) -> Result<NaiveDate> {
    Ok(Local
        .timestamp_opt(at.floor() as i64, 0)
        .single()
        .context("本机时间超出范围")?
        .date_naive())
}

pub fn midnight(now: f64, ago: u64) -> Result<f64> {
    let day = date(now)?
        .checked_sub_days(Days::new(ago))
        .context("日期超出范围")?;
    let stamp = day.and_hms_opt(0, 0, 0).context("本机日期无效")?;
    // A local day can begin after a DST jump.
    for minute in 0..=180 {
        if let Some(time) = (stamp + chrono::TimeDelta::minutes(minute))
            .and_local_timezone(Local)
            .earliest()
        {
            return Ok(time.timestamp().max(0) as f64);
        }
    }
    anyhow::bail!("无法确定当地午夜")
}

pub fn writer(path: &Path) -> Result<Connection> {
    if path.try_exists()? {
        files::open_regular(path)?;
    }
    let db = Connection::open(path)?;
    db.busy_timeout(std::time::Duration::from_secs(2))?;
    db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA foreign_keys=ON;")?;
    db.execute_batch(SCHEMA)?;
    prepare(&db)?;
    Ok(db)
}

pub fn reader(path: &Path) -> Result<Connection> {
    ensure!(path.symlink_metadata()?.is_file(), "缺少本机历史库");
    let db = Connection::open_with_flags(path, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    db.busy_timeout(std::time::Duration::from_millis(800))?;
    db.execute_batch("PRAGMA trusted_schema=OFF;")?;
    prepare(&db)?;
    Ok(db)
}

pub(crate) fn prepare(db: &Connection) -> Result<()> {
    db.execute_batch("CREATE TEMP TABLE api_rates(
        model TEXT,long INTEGER,fresh INTEGER,read INTEGER,output INTEGER,write INTEGER,
        ci INTEGER,cr INTEGER,co INTEGER,PRIMARY KEY(model,long)) WITHOUT ROWID;
        CREATE TEMP TABLE session_projects(session TEXT PRIMARY KEY,project TEXT NOT NULL) WITHOUT ROWID;
        CREATE TEMP TABLE quota_owners(session TEXT PRIMARY KEY,matched INTEGER) WITHOUT ROWID;")?;
    let edition = pricing::current();
    let mut insert = db.prepare("INSERT INTO api_rates VALUES(?,?,?,?,?,?,?,?,?)")?;
    for (model, rate) in &edition.models {
        let [ci, cr, co] = rate.credits.map(|v| (v * 100.).round_ties_even() as i64);
        for (long, prices) in [(false, rate.short), (true, rate.long)] {
            let [fresh, read, out, write] = pricing::nano(prices);
            insert.execute(params![model, long, fresh, read, out, write, ci, cr, co])?;
        }
    }
    let limit = edition.standard_limit;
    db.execute_batch(&format!("CREATE TEMP VIEW priced AS
      SELECT b.*, (b.inputs-b.cached-b.writes)*r.fresh + b.cached*r.read+b.tokens*r.output+b.writes*r.write AS nano,
        (b.inputs-b.cached)*r.ci+b.cached*r.cr+b.tokens*r.co AS credit_units
      FROM measured_batches b LEFT JOIN api_rates r ON r.model=b.requested AND r.long=(b.inputs>{limit});
      CREATE TEMP VIEW quota_rows AS SELECT p.*,coalesce(matched,CASE WHEN device IS NULL THEN 1 END) AS eligible
      FROM priced p LEFT JOIN quota_owners USING(session);"))?;
    Ok(())
}

pub fn rows(db: &Connection, sql: &str, bindings: impl Params) -> Result<Vec<Value>> {
    let mut stmt = db.prepare_cached(sql)?;
    let names = stmt
        .column_names()
        .into_iter()
        .map(str::to_string)
        .collect::<Vec<_>>();
    let result = stmt
        .query_map(bindings, |row| {
            let mut out = serde_json::Map::with_capacity(names.len());
            for (idx, name) in names.iter().enumerate() {
                let value = match row.get_ref(idx)? {
                    ValueRef::Null => Value::Null,
                    ValueRef::Integer(n) => json!(n),
                    ValueRef::Real(n) => json!(n),
                    ValueRef::Text(_) => Value::String(row.get(idx)?),
                    other => {
                        return Err(rusqlite::Error::InvalidColumnType(
                            idx,
                            name.clone(),
                            other.data_type(),
                        ));
                    }
                };
                out.insert(name.clone(), value);
            }
            Ok(Value::Object(out))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    Ok(result)
}

pub fn one(db: &Connection, sql: &str, params: impl Params) -> Result<Value> {
    rows(db, sql, params)?.pop().context("没有可用的汇总数据")
}

pub fn set_anchor(path: &Path, day: u8) -> Result<()> {
    ensure!((1..=31).contains(&day), "续费日无效");
    let conn = writer(path)?;
    conn.execute(
        "INSERT OR REPLACE INTO subscription_preferences VALUES(1,?)",
        [day],
    )?;
    Ok(())
}

pub const SUMS: &str =
    "count(*) AS count,coalesce(sum(tokens),0) AS tokens,count(inputs) AS accounted,
        sum(inputs) AS inputs,sum(cached) AS cached,sum(writes) AS writes,count(nano) AS priced";

pub fn save_days(
    db: &Connection,
    start: f64,
    end: f64,
    missing: &[f64],
    retiring: bool,
) -> Result<()> {
    let mode = if retiring { "IGNORE" } else { "REPLACE" };
    let sql=format!("INSERT OR {mode} INTO usage_days SELECT date(CAST(at AS INTEGER),'unixepoch','localtime') AS day,
        {SUMS},sum(nano),sum(credit_units),0 FROM priced WHERE at>=? AND at<? GROUP BY day");
    db.execute(&sql, [start, end])?;
    for &at in missing.iter().filter(|&&at| start <= at && at < end) {
        db.execute(
            "UPDATE usage_days SET partial=1 WHERE day=?",
            [date(at)?.to_string()],
        )?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn legacy_batches_keep_their_identifiers_and_prices_while_the_reader_is_read_only() -> Result<()>
    {
        let temp = tempfile::tempdir()?;
        let path = temp.path().join("history.sqlite3");
        let old = Connection::open(&path)?;
        old.execute_batch(SCHEMA)?;
        old.execute_batch("INSERT INTO batches VALUES('u','k',10,'s','gpt-6.3-astra','未采集','','未采集','missing',100,NULL);
              INSERT INTO accounting VALUES('u',100,20,10)")?;
        drop(old);
        let read = reader(&path)?;
        assert_eq!(
            one(&read, "SELECT uid,nano FROM priced", [])?,
            json!({"uid":"u","nano":4668000})
        );
        assert!(read.execute("DELETE FROM batches", []).is_err());
        Ok(())
    }
}
