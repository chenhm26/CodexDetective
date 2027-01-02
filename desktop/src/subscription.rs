use crate::{db, history::Snapshot, meters, pricing};
use anyhow::{Context, Result, ensure};
use chrono::{Datelike, Months, NaiveDate};
use rusqlite::{Connection, OptionalExtension, functions::FunctionFlags, params};
use serde_json::{Value, json};

fn month_bounds(day: NaiveDate, anchor: u32) -> (NaiveDate, NaiveDate) {
    let base = day.with_day(1).unwrap();
    let boundary = |first: NaiveDate| {
        first
            .with_day(anchor)
            .unwrap_or_else(|| (first + Months::new(1)).pred_opt().unwrap())
    };
    let start = boundary(base);
    if day < start {
        (boundary(base - Months::new(1)), start)
    } else {
        (start, boundary(base + Months::new(1)))
    }
}

pub fn months(
    conn: &Connection,
    now: f64,
    billing: Option<u32>,
    page: u64,
    size: u64,
    export: bool,
) -> Result<Value> {
    let anchor = billing
        .or(conn
            .query_row(
                "SELECT anchor FROM subscription_preferences WHERE id=1",
                [],
                |r| r.get(0),
            )
            .optional()?)
        .unwrap_or(1);
    ensure!((1..=31).contains(&anchor), "无效的月度起算日");
    let today = db::date(now)?;
    let (start, end) = month_bounds(today, anchor);
    conn.create_scalar_function(
        "month_start",
        1,
        FunctionFlags::SQLITE_DETERMINISTIC | FunctionFlags::SQLITE_UTF8,
        move |ctx| {
            let raw = ctx.get::<String>(0)?;
            let day = raw
                .parse::<NaiveDate>()
                .map_err(|e| rusqlite::Error::UserFunctionError(Box::new(e)))?;
            if !(1..=9999).contains(&day.year()) {
                return Err(rusqlite::Error::InvalidQuery);
            }
            Ok(month_bounds(day, anchor).0.to_string())
        },
    )?;
    let fields="sum(count) AS count,sum(tokens) AS tokens,sum(accounted) AS accounted,
        sum(inputs) AS inputs,sum(cached) AS cached,sum(writes) AS writes,sum(priced) AS priced,
        sum(nano)/1e9 AS usd,sum(credit_units)/1e8 AS credits,max(partial) AS partial,min(day) AS first,max(day) AS last";
    let sql = format!(
        "SELECT month_start(day) AS start,{fields} FROM usage_days WHERE day<=? GROUP BY 1"
    );
    let (count, first): (u64, Option<String>) = conn.query_row(
        &format!("SELECT count(*),min(start) FROM ({sql})"),
        [today.to_string()],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?;
    let pages = count.div_ceil(size).max(1);
    let page = page.min(pages);
    let mut items = db::rows(
        conn,
        &format!("{sql} ORDER BY start DESC LIMIT ? OFFSET ?"),
        params![
            today.to_string(),
            if export { -1 } else { size as i64 },
            if export { 0 } else { (page - 1) * size }
        ],
    )?;
    let decorate = |r: &mut Value| -> Result<()> {
        let lower = r["start"]
            .as_str()
            .context("账期缺少起点")?
            .parse::<NaiveDate>()?;
        let partial = r["partial"] == 1
            || (r["start"].as_str() == first.as_deref()
                && r["first"].as_str() > r["start"].as_str());
        r["end"] = json!(month_bounds(lower, anchor).1.to_string());
        r["active"] = json!(lower == start);
        r["partial"] = json!(partial);
        Ok(())
    };
    for row in &mut items {
        decorate(row)?;
    }
    let days = db::rows(
        conn,
        "SELECT day,count,inputs,tokens,priced,accounted,nano/1e9 AS usd FROM usage_days WHERE day>=? AND day<=? ORDER BY day",
        [start.to_string(), today.to_string()],
    )?;
    let current = if days.is_empty() {
        json!({"start":start.to_string(),"end":end.to_string(),"active":true,"count":0,"accounted":0,"tokens":0,
        "inputs":null,"cached":null,"writes":null,"priced":0,"usd":null,"credits":null})
    } else {
        let mut row = db::one(
            conn,
            &format!("SELECT ? AS start,{fields} FROM usage_days WHERE day>=? AND day<=?"),
            [start.to_string(), start.to_string(), today.to_string()],
        )?;
        decorate(&mut row)?;
        row
    };
    Ok(
        json!({"anchor":anchor,"current":current,"days":days,"items":items,"filtered":count,"page":page,"pages":pages}),
    )
}

pub fn weeks(conn: &Connection, page: u64, size: u64, export: bool) -> Result<Value> {
    let count: u64 = conn.query_row("SELECT count(*) FROM weekly_usage", [], |r| r.get(0))?;
    let pages = if export {
        1
    } else {
        count.div_ceil(size).max(1)
    };
    let page = page.min(pages);
    let rows = db::rows(
        conn,
        "SELECT * FROM weekly_summary LEFT JOIN weekly_days USING(start) ORDER BY start DESC LIMIT ? OFFSET ?",
        params![if export { -1 } else { size as i64 }, (page - 1) * size],
    )?;
    Ok(json!({"items":rows,"filtered":count,"page":page,"pages":pages}))
}

#[derive(Default)]
struct Sample {
    total: u64,
    remote: u64,
    remote_accounted: u64,
    unknown: u64,
    groups: Vec<Value>,
}

fn sample(conn: &Connection, start: f64, end: f64, versioned: bool) -> Result<Sample> {
    let mut result = Sample::default();
    let limit = pricing::current().standard_limit;
    let mut tiers = pricing::EDITIONS
        .iter()
        .map(|e| e.standard_limit)
        .collect::<Vec<_>>();
    tiers.sort_unstable();
    tiers.dedup();
    let edition = if versioned {
        let dates = pricing::EDITIONS
            .iter()
            .enumerate()
            .rev()
            .map(|(i, e)| format!("WHEN at>={} THEN {i} ", e.start))
            .collect::<String>();
        let floors = tiers
            .into_iter()
            .rev()
            .map(|n| format!("WHEN inputs>{n} THEN {} ", n + 1))
            .collect::<String>();
        format!("CASE {dates} ELSE -1 END, CASE {floors} ELSE 0 END")
    } else {
        "NULL,NULL".into()
    };
    let mut stmt = conn.prepare_cached(&format!(
        "SELECT eligible,inputs IS NOT NULL AS accounted,requested,inputs>{limit},
        {edition},count(*),count(device),sum(inputs),sum(cached),sum(writes),sum(tokens)
        FROM quota_rows WHERE at>=? AND at<? GROUP BY 1,2,3,4,5,6 ORDER BY 3,4,5,6"
    ))?;
    let mut rows = stmt.query([start, end])?;
    while let Some(row) = rows.next()? {
        let n: u64 = row.get(6)?;
        let remote: u64 = row.get(7)?;
        match row.get::<_, Option<bool>>(0)? {
            None => {
                result.unknown += n;
                continue;
            }
            Some(false) => continue,
            _ => {}
        }
        result.total += n;
        result.remote += remote;
        if !row.get::<_, bool>(1)? {
            continue;
        }
        result.remote_accounted += remote;
        let mut group = json!({"model":row.get::<_,String>(2)?,"long":row.get::<_,i64>(3)?,"count":n,
            "inputs":row.get::<_,u64>(8)?,"cached":row.get::<_,u64>(9)?,"writes":row.get::<_,u64>(10)?,"output":row.get::<_,u64>(11)?});
        if versioned {
            group["edition"] = json!(
                pricing::EDITIONS
                    .get(row.get::<_, i64>(4)? as usize)
                    .map(|e| &e.id)
            );
            group["floor"] = json!(row.get::<_, u64>(5)?);
        }
        result.groups.push(group);
    }
    Ok(result)
}

pub fn report(
    conn: &Connection,
    snapshot: &Snapshot,
    now: f64,
    tariff: Option<bool>,
) -> Result<Value> {
    let mut report = snapshot.report.clone();
    // Indexing a missing report mutably would turn null into {"windows":null}.
    let Some(windows) = report.get_mut("windows").and_then(Value::as_array_mut) else {
        return Ok(Value::Null);
    };
    for w in windows {
        let expired = now >= w["reset"].as_f64().unwrap_or_default();
        w["expired"] = json!(expired);
        w["total"] = json!(0);
        w["remoteCount"] = json!(0);
        w["incomplete"] = json!(false);
        if tariff.is_some() {
            w["sample"] = json!([]);
        }
        if expired || w["delta"].as_f64().unwrap_or_default() <= 0. {
            continue;
        }
        if let (Some(start), Some(end)) = (w["start"].as_f64(), w["end"].as_f64()) {
            let sample = sample(
                conn,
                start.next_up(),
                end.next_up(),
                tariff.unwrap_or(false),
            )?;
            w["total"] = json!(sample.total);
            w["remoteCount"] = json!(sample.remote);
            let missing = sample.unknown > 0 || snapshot.remote_gap > start;
            w["remoteIncomplete"] = json!(missing);
            w["incomplete"] = json!(missing || snapshot.skipped.iter().any(|&at| at > start));
            if tariff.is_some() {
                w["sample"] = json!(sample.groups);
            }
        }
    }
    Ok(report)
}

pub fn quota(
    conn: &Connection,
    snapshot: &Snapshot,
    now: f64,
    span: (f64, f64),
    paging: (u64, u64),
    tariff: Option<&str>,
) -> Result<Value> {
    let versioned = tariff == Some(&pricing::current().id);
    let (start, end) = span;
    let data = sample(conn, start, end, versioned)?;
    let mut result = json!({"period":data.groups,"remoteCount":data.remote_accounted,"unverified":data.unknown,
        "remoteIncomplete":snapshot.remote_gap>0. && snapshot.remote_gap>=start,
        "report":report(conn,snapshot,now,Some(versioned))?,"customProviders":!snapshot.custom.is_empty()});
    if tariff.is_some() {
        result["tariff"] = json!(if versioned {
            pricing::current().id.as_str()
        } else {
            "mismatch"
        });
        result["creditStart"] = json!(meters::credit_start());
    }
    let weekly = weeks(conn, paging.0, paging.1, false)?;
    for (src, dst) in [
        ("items", "cycles"),
        ("filtered", "cycleCount"),
        ("page", "cyclePage"),
        ("pages", "cyclePages"),
    ] {
        result[dst] = weekly[src].clone();
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn renewal_on_the_31st_returns_to_march_31_after_february() {
        let (a, b) = month_bounds("2028-03-01".parse().unwrap(), 31);
        assert_eq!(
            (a.to_string(), b.to_string()),
            ("2028-02-29".into(), "2028-03-31".into())
        );
    }
    #[test]
    fn custom_and_unverified_remote_usage_cannot_inflate_quota() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let db = db::writer(&temp.path().join("history.sqlite3"))?;
        db.execute_batch("INSERT INTO paired_batches VALUES('u','peer','d',1,'s','m',100,NULL,1,0,0,'direct','stamp');
            INSERT INTO batches VALUES('v','relay',1,'s','m','—','','未采集','missing',10,NULL);
            INSERT INTO accounting VALUES('v',10,0,0);
            INSERT INTO quota_owners VALUES('relay',0)")?;
        let result = sample(&db, 0., 5., true)?;
        assert_eq!((result.total, result.unknown), (0, 1));
        Ok(())
    }
}
