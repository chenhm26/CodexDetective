//! Validated query parameters and a consistent SQLite snapshot for counts, pages and exports.
use crate::{
    db,
    files::Paths,
    history::{Snapshot, median, tenth},
    projects, subscription,
};
use anyhow::{Context, Result, bail, ensure};
use rusqlite::{Connection, params_from_iter, types::Value as Sql};
use serde_json::{Value, json};
use std::collections::{BTreeMap, HashMap, HashSet};

const PRICE: &str = "count(nano) AS priced,sum(nano)/1e9 AS usd";
const METRICS:&str="count(*) AS count,count(device) AS remoteCount,coalesce(sum(tokens),0) AS tokens,
    count(batch) AS timed,max(at) AS at,round(max(batch),1) AS peak,round(avg(batch),1) AS avg,
    count(*) FILTER(WHERE category='matched') AS matched,count(*) FILTER(WHERE category='diff') AS diff,
    count(*) FILTER(WHERE category='missing') AS missing,count(*) FILTER(WHERE category='unknown') AS unknown";
const CHECKS:&str="count(*) AS count,sum(tokens) AS tokens,count(*) FILTER(WHERE category IN ('matched','diff')) AS checked,
    count(*) FILTER(WHERE category='diff') AS diff";
const CALLS: &str = "session AS key,at,selected,requested,reported,source,status,category,tokens,batch,inputs,cached,writes,nano/1e9 AS usd";
const PAIRS: &str = "requested,reported,count(*) AS count,sum(tokens) AS tokens";
const DAY: &str = "date(CAST(at AS INTEGER),'unixepoch','localtime')";

pub fn valid_key(s: &str) -> bool {
    s.len() == 16
        && s.bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}

#[derive(Debug)]
struct Query {
    start: f64,
    end: f64,
    view: String,
    key: String,
    kind: String,
    project: Option<String>,
    local: bool,
    order: &'static str,
    page: u64,
    size: u64,
    tariff: Option<String>,
    anchor: Option<u32>,
    legacy: bool,
}

impl Query {
    fn parse(query: &str, now: f64) -> Result<Self> {
        ensure!(query.len() <= 4096, "统计参数过长");
        let mut p = HashMap::new();
        for (k, v) in url::form_urlencoded::parse(query.as_bytes()) {
            ensure!(
                matches!(
                    k.as_ref(),
                    "view"
                        | "hours"
                        | "start"
                        | "end"
                        | "key"
                        | "kind"
                        | "project"
                        | "scope"
                        | "sort"
                        | "page"
                        | "size"
                        | "tariff"
                        | "anchor"
                ),
                "未知筛选参数"
            );
            ensure!(
                p.insert(k.into_owned(), v.into_owned()).is_none(),
                "重复筛选参数"
            );
        }
        let get = |k: &str| p.get(k).map(String::as_str);
        let hours = get("hours").unwrap_or("24").parse::<u64>()?;
        let start = get("start")
            .map(str::parse)
            .transpose()?
            .unwrap_or(now - hours as f64 * 3600.);
        let end = get("end")
            .map(str::parse)
            .transpose()?
            .unwrap_or(now + 0.001);
        ensure!(
            matches!(hours, 1 | 24 | 168 | 360)
                && start.is_finite()
                && end.is_finite()
                && end > start,
            "无效的时间范围"
        );
        let page = get("page").unwrap_or("1").parse()?;
        let size = get("size").unwrap_or("20").parse()?;
        ensure!(
            (1..=1 << 31).contains(&page) && matches!(size, 10 | 20 | 50 | 100),
            "页码或每页条数无效"
        );
        let view = get("view").unwrap_or("calls");
        ensure!(
            matches!(
                view,
                "calls"
                    | "sessions"
                    | "projects"
                    | "choices"
                    | "models"
                    | "performance"
                    | "daily"
                    | "export"
                    | "months"
                    | "months_export"
                    | "weeks"
                    | "weeks_export"
                    | "quota"
            ),
            "视图不受支持"
        );
        let key = get("key").unwrap_or("");
        let kind = get("kind").unwrap_or("all");
        ensure!(
            (key.is_empty() || valid_key(key))
                && matches!(
                    kind,
                    "all" | "matched" | "missing" | "issues" | "diff" | "unknown"
                )
                && (view == "calls" || (key.is_empty() && kind == "all")),
            "明细筛选不可用"
        );
        let local = get("scope") == Some("local");
        ensure!(
            !p.contains_key("scope") || (local && matches!(view, "calls" | "choices")),
            "无效的数据范围"
        );
        let project = get("project");
        ensure!(
            project.is_none_or(|k| view == "sessions" && (valid_key(k) || k == "unknown")),
            "项目筛选无效"
        );
        ensure!(get("tariff").is_none() || view == "quota", "费率参数无效");
        ensure!(
            get("sort").is_none() || matches!(view, "projects" | "sessions"),
            "无效的排序方式"
        );
        let order = match get("sort").unwrap_or("at") {
            "at" => "at DESC,key",
            "tokens" => "tokens DESC,key",
            "avg" => "avg DESC,key",
            "usd" => "usd DESC,key",
            _ => bail!("排序方式无效"),
        };
        let anchor = get("anchor").map(str::parse).transpose()?;
        ensure!(
            anchor.is_none_or(|day| view.starts_with("months") && (1..=31).contains(&day)),
            "无效的起算日"
        );
        Ok(Self {
            start: start.max(db::midnight(now, 14)?),
            end: end.min(now + 0.001),
            view: view.into(),
            key: key.into(),
            kind: kind.into(),
            project: project.map(str::to_string),
            local,
            order,
            page,
            size,
            tariff: get("tariff").map(str::to_string),
            anchor,
            legacy: !p.contains_key("view"),
        })
    }

    fn bounds(&self, count: u64) -> (u64, u64, u64) {
        let pages = count.div_ceil(self.size).max(1);
        let page = self.page.min(pages);
        (page, pages, (page - 1) * self.size)
    }
}

pub fn read(paths: &Paths, snapshot: &Snapshot, query: &str, now: f64) -> Result<Value> {
    let mut q = Query::parse(query, now)?;
    let mut conn = db::reader(&paths.db())?;
    let db = conn.transaction()?;
    let (names, partial) = if q.view == "projects" || q.project.is_some() {
        projects::prepare(&db, &paths.home, snapshot, now)?
    } else {
        (HashMap::new(), false)
    };
    let period = q.view.starts_with("months") || q.view.starts_with("weeks");
    if period || q.view == "quota" {
        snapshot.prepare_owners(&db)?;
    }
    if q.view == "quota" {
        q.start = q
            .start
            .max(snapshot.report["since"].as_f64().unwrap_or_default());
    }
    let mut result = if period {
        let export = q.view.ends_with("_export");
        let mut view = if q.view.starts_with("months") {
            subscription::months(&db, now, q.anchor, q.page, q.size, export)?
        } else {
            subscription::weeks(&db, q.page, q.size, export)?
        };
        view["now"] = json!(now);
        view["report"] = subscription::report(&db, snapshot, now, None)?;
        view["customProviders"] = json!(!snapshot.custom.is_empty());
        view
    } else {
        let mut result = details(&db, snapshot, &q, &names)?;
        if q.view == "projects" || q.project.is_some() {
            result["projectsPartial"] = json!(partial);
        }
        if q.view == "quota" {
            result["quota"] = subscription::quota(
                &db,
                snapshot,
                now,
                (q.start, q.end),
                (q.page, q.size),
                q.tariff.as_deref(),
            )?;
        }
        result
    };
    let cached = if period {
        result["filtered"].as_u64().unwrap_or_default() > 0
    } else {
        db.query_row(
            "SELECT EXISTS(SELECT 1 FROM measured_batches LIMIT 1)",
            [],
            |row| row.get(0),
        )?
    };
    result["ready"] = json!(snapshot.synced > 0. || cached);
    result["synced"] = json!(snapshot.synced);
    result["refreshing"] = json!(snapshot.synced == 0.);
    result["progress"] = json!(snapshot.progress);
    result["error"] = json!(snapshot.error);
    db.commit()?;
    Ok(result)
}

fn scope(q: &Query) -> (String, Vec<Sql>) {
    let mut sql = if q.view == "quota" {
        " FROM quota_rows"
    } else {
        " FROM priced"
    }
    .to_owned();
    if q.view == "projects" || q.project.is_some() {
        sql.push_str(" LEFT JOIN session_projects USING(session)");
    }
    sql.push_str(" WHERE at>=? AND at<?");
    let mut args = vec![Sql::Real(q.start), Sql::Real(q.end)];
    if q.local {
        sql.push_str(" AND device IS NULL");
    }
    if q.view == "quota" {
        sql.push_str(" AND eligible");
    }
    if !q.key.is_empty() {
        sql.push_str(" AND session=?");
        args.push(Sql::Text(q.key.clone()));
    }
    if let Some(project) = &q.project {
        if project == "unknown" {
            sql.push_str(" AND project IS NULL");
        } else {
            sql.push_str(" AND project=?");
            args.push(Sql::Text(project.clone()));
        }
    }
    (sql, args)
}

fn details(
    db: &Connection,
    snapshot: &Snapshot,
    q: &Query,
    names: &HashMap<String, String>,
) -> Result<Value> {
    let (scope, args) = scope(q);
    let mut data = json!({"sessions":[],"items":[],"models":[],"start":q.start,"end":q.end,"page":1,"pages":1,
        "skipped":snapshot.skipped.iter().filter(|&&at|at>=q.start).count()});
    if q.view == "choices" {
        let keys = db::rows(
            db,
            &format!("SELECT session{scope} GROUP BY session ORDER BY max(at) DESC,session"),
            params_from_iter(&args),
        )?;
        data["filtered"] = json!(keys.len());
        data["total"] = Value::Null;
        data["sessions"] = json!(
            keys.iter()
                .map(|s| snapshot.session(s["session"].as_str().unwrap_or_default()))
                .collect::<Vec<_>>()
        );
        return Ok(data);
    }
    let total = db::one(
        db,
        &format!("SELECT {PRICE},{METRICS}{scope}"),
        params_from_iter(&args),
    )?;
    let count = |kind: &str| total[kind].as_u64().unwrap_or_default();
    let mut filtered = count("count");
    match q.view.as_str() {
        "calls" => {
            let mut condition = scope.clone();
            if q.kind == "issues" {
                condition.push_str(" AND category IN ('diff','unknown')");
                filtered = count("diff") + count("unknown");
            } else if q.kind != "all" {
                condition.push_str(&format!(" AND category='{}'", q.kind));
                filtered = count(&q.kind);
            }
            if !q.key.is_empty()
                && filtered == 0
                && matches!(q.kind.as_str(), "issues" | "diff" | "unknown")
            {
                data["allIssues"]=json!(db.query_row("SELECT count(*) FROM local_batches WHERE at>=? AND at<? AND category IN ('diff','unknown')",
                    [q.start,q.end],|r|r.get::<_,u64>(0))?);
            }
            let (page, pages, offset) = q.bounds(filtered);
            let sql = format!(
                "SELECT {CALLS}{condition} ORDER BY at DESC,seq DESC LIMIT {} OFFSET {offset}",
                q.size
            );
            let rows = db::rows(db, &sql, params_from_iter(&args))?;
            let mut ids = HashSet::new();
            let mut sessions = vec![];
            if q.key.is_empty() {
                for row in &rows {
                    if let Some(id) = row["key"].as_str().filter(|s| ids.insert(*s)) {
                        sessions.push(snapshot.session(id));
                    }
                }
            } else {
                sessions.push(snapshot.session(&q.key));
            }
            data["sessions"] = Value::Array(sessions);
            data["items"] = Value::Array(rows);
            data["page"] = json!(page);
            data["pages"] = json!(pages);
            if q.legacy {
                data["models"] = json!(db::rows(
                    db,
                    &format!(
                        "SELECT {PAIRS},{PRICE}{scope} GROUP BY requested,reported ORDER BY count DESC,requested,reported LIMIT {} OFFSET {offset}",
                        q.size
                    ),
                    params_from_iter(&args)
                )?);
            }
        }
        "export" => {
            let models = analysis_rows(db, "performance", &scope, &args, "")?;
            let days = analysis_rows(db, "daily", &scope, &args, "")?;
            let cycles = db::rows(
                db,
                "SELECT * FROM weekly_summary WHERE start<? AND end>? ORDER BY start DESC",
                [q.end, q.start],
            )?;
            data["analysis"] = json!({"models":models,"days":days,"cycles":cycles});
            data["alerts"] = json!(snapshot.alerts);
        }
        "quota" => {}
        view => {
            let group = match view {
                "sessions" => "session",
                "projects" => "coalesce(project,'unknown')",
                "models" => "requested,reported",
                "performance" => "requested",
                "daily" => DAY,
                _ => bail!("未知统计类型"),
            };
            filtered = db.query_row(
                &format!("SELECT count(*) FROM (SELECT 1{scope} GROUP BY {group})"),
                params_from_iter(&args),
                |r| r.get(0),
            )?;
            let (page, pages, offset) = q.bounds(filtered);
            let limit = format!("LIMIT {} OFFSET {offset}", q.size);
            data["page"] = json!(page);
            data["pages"] = json!(pages);
            if matches!(view, "performance" | "daily") {
                let list = analysis_rows(db, view, &scope, &args, &limit)?;
                if view == "daily" {
                    data["analysis"] = json!({"days":list});
                } else {
                    data["analysis"] = json!({"models":list});
                    data["alerts"] = json!(snapshot.alerts);
                    data["compared"] = json!(snapshot.compared);
                }
            } else {
                let (select, order) = match view {
                    "sessions" => (format!("session AS key,{PRICE},{METRICS}"), q.order),
                    "projects" => (
                        format!(
                            "coalesce(project,'unknown') AS key,count(DISTINCT session) AS sessionCount,{PRICE},{METRICS}"
                        ),
                        q.order,
                    ),
                    _ => (format!("{PAIRS},{PRICE}"), "count DESC,requested,reported"),
                };
                let mut rows = db::rows(
                    db,
                    &format!("SELECT {select}{scope} GROUP BY {group} ORDER BY {order} {limit}"),
                    params_from_iter(&args),
                )?;
                for row in &mut rows {
                    if let Some(id) = row["key"].as_str() {
                        if view == "sessions" {
                            let label = snapshot.session(id);
                            row.as_object_mut()
                                .unwrap()
                                .extend(label.as_object().unwrap().clone());
                        } else {
                            row["name"] = json!(names.get(id).context("缺少项目标签")?);
                        }
                    }
                }
                data[view] = Value::Array(rows);
            }
        }
    }
    data["total"] = total;
    data["filtered"] = json!(filtered);
    Ok(data)
}

fn analysis_rows(
    db: &Connection,
    view: &str,
    scope: &str,
    args: &[Sql],
    limit: &str,
) -> Result<Vec<Value>> {
    if view == "daily" {
        let mut days=db::rows(db,&format!("SELECT {DAY} AS day,{PRICE},{CHECKS},json_group_array(DISTINCT requested) AS models
            {scope} GROUP BY day ORDER BY day DESC {limit}"),params_from_iter(args))?;
        for day in &mut days {
            let mut models: Vec<String> =
                serde_json::from_str(day["models"].as_str().context("模型分组不可用")?)?;
            models.sort();
            day["models"] = json!(models);
        }
        return Ok(days);
    }
    let mut models=db::rows(db,&format!("SELECT requested AS model,{PRICE},{CHECKS},count(batch) AS timed,round(avg(batch),1) AS avg,round(max(batch),1) AS peak
        {scope} GROUP BY requested ORDER BY count DESC,model {limit}"),params_from_iter(args))?;
    let mut speeds: BTreeMap<String, Vec<f64>> = BTreeMap::new();
    let mut rows = db.prepare(&format!(
        "SELECT requested,batch {scope} AND batch IS NOT NULL"
    ))?;
    let mut query = rows.query(params_from_iter(args))?;
    while let Some(row) = query.next()? {
        speeds.entry(row.get(0)?).or_default().push(row.get(1)?);
    }
    for m in &mut models {
        m["median"] = json!(
            speeds
                .get_mut(m["model"].as_str().unwrap_or_default())
                .and_then(|v| median(v))
                .map(tenth)
        );
    }
    Ok(models)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn invalid_or_ambiguous_query_fields_are_rejected_before_sql() {
        for q in [
            "hours=3",
            "page=-1",
            "start=NaN",
            "scope=other",
            "view=projects&sort=key%3BDROP",
            "kind=all&kind=matched",
            "view=choices&key=abcdefghijklmnop",
            "view=months&anchor=32",
        ] {
            assert!(Query::parse(q, 1e9).is_err(), "{q}");
        }
    }
}
