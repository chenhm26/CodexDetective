//! Project assignment uses Codex metadata. Workspace paths are labels only, never opened.
use crate::{
    db,
    files::read_only,
    history::{ProjectMap, Snapshot},
    index::{basename, columns},
    key,
    session::text,
};
use anyhow::Result;
use rusqlite::{Connection, params};
use serde_json::Value;
use std::{
    collections::{HashMap, HashSet},
    path::Path,
};

fn directory(raw: &str) -> Option<(String, String)> {
    let windows = !raw.starts_with('/');
    let mut s = raw.to_owned();
    if windows {
        s = raw.replace('/', "\\");
        if let Some(name) = s.strip_prefix(r"\\?\UNC\") {
            s = format!(r"\\{name}");
        } else if let Some(name) = s.strip_prefix(r"\\?\") {
            s = name.into();
        }
        if !s.starts_with('\\') && !s.get(1..3).is_some_and(|s| s == ":\\") {
            return None;
        }
    }
    let delimiter = if windows { '\\' } else { '/' };
    let mut parts = vec![];
    for part in s.split(delimiter) {
        match part {
            "" | "." => {}
            ".." => {
                parts.pop();
            }
            name => parts.push(name),
        }
    }
    let name = parts.last()?.to_string();
    let mut joined = parts.join(&delimiter.to_string());
    if windows {
        joined = joined.to_lowercase();
        if s.starts_with(r"\\") {
            joined = format!(r"\\{joined}");
        }
    } else {
        joined = format!("/{joined}");
    }
    Some((joined, name))
}

#[derive(Default)]
struct Projects {
    names: HashMap<String, String>,
    roots: HashMap<String, HashSet<String>>,
    aliases: HashMap<String, String>,
    assignments: HashMap<String, String>,
    unassigned: HashSet<String>,
    partial: bool,
}

impl Projects {
    fn root(&mut self, id: &str, path: &str) {
        if let Some((folder, _)) = directory(path) {
            self.roots.entry(folder).or_default().insert(id.into());
        }
    }

    fn load(&mut self, db: &Connection, home: &Path) -> Result<()> {
        if !columns(db, "projects")?.is_empty() {
            for r in db::rows(db, "SELECT id,name FROM projects", [])? {
                self.names
                    .insert(text(&r, "id").into(), text(&r, "name").into());
            }
            if !columns(db, "project_roots")?.is_empty() {
                for r in db::rows(db, "SELECT project_id,path FROM project_roots", [])? {
                    let id = text(&r, "project_id");
                    if self.names.contains_key(id) {
                        self.root(id, text(&r, "path"));
                    }
                }
            }
        }
        let path = home.join(".codex-global-state.sqlite");
        if !path.try_exists()? {
            return Ok(());
        }
        let settings = read_only(&path)?;
        let mut options = Value::Null;
        for r in db::rows(&settings,"SELECT key,value FROM settings WHERE scope='global' AND key IN (
            'local-projects','thread-project-assignments','projectless-thread-ids','app-server-project-id-by-legacy-project-id-by-host')",[])? {
            match serde_json::from_str::<Value>(text(&r,"value")) {
                Ok(value)=>options[text(&r,"key")]=value,
                Err(_)=>self.partial=true
            }
        }
        for (_, mapping) in options["app-server-project-id-by-legacy-project-id-by-host"]
            .as_object()
            .into_iter()
            .flatten()
        {
            for (old, raw) in mapping.as_object().into_iter().flatten() {
                if let Some(new) = raw.as_str().filter(|id| self.names.contains_key(*id)) {
                    self.aliases.insert(old.into(), new.into());
                }
            }
        }
        for (id, v) in options["local-projects"].as_object().into_iter().flatten() {
            let id = self.aliases.get(id).unwrap_or(id).clone();
            self.names.insert(id.clone(), text(v, "name").into());
            for path in v["rootPaths"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
            {
                self.root(&id, path);
            }
        }
        for (id, v) in options["thread-project-assignments"]
            .as_object()
            .into_iter()
            .flatten()
        {
            if v["projectKind"] == "local"
                && let Some(project) = v["projectId"].as_str()
            {
                self.assignments.insert(
                    id.clone(),
                    self.aliases
                        .get(project)
                        .map_or(project, String::as_str)
                        .into(),
                );
            }
        }
        self.unassigned.extend(
            options["projectless-thread-ids"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .map(str::to_string),
        );
        Ok(())
    }

    fn assign(&self, thread: &str, cwd: &str, project: &str) -> Option<(String, String)> {
        if self.unassigned.contains(thread) {
            return None;
        }
        let dir = directory(cwd);
        let mut id = self.assignments.get(thread).map_or(project, String::as_str);
        if id.is_empty()
            && let Some((folder, _)) = &dir
            && let Some(ids) = self.roots.get(folder).filter(|v| v.len() == 1)
        {
            id = ids.iter().next()?;
        }
        if let Some(name) = self.names.get(id).filter(|s| !s.trim().is_empty()) {
            let label = if directory(name).is_some() {
                basename(name)
            } else {
                name
            };
            return Some((key(&format!("project\0{id}")), label.into()));
        }
        dir.map(|(folder, name)| (key(&format!("folder\0{folder}")), name))
    }
}

fn local(home: &Path, since: f64, map: &mut ProjectMap) -> Result<bool> {
    let path = home.join("state_5.sqlite");
    if !path.try_exists()? {
        return Ok(false);
    }
    let db = read_only(&path)?;
    let mut projects = Projects::default();
    if let Err(e) = projects.load(&db, home) {
        eprintln!("无法完整读取项目设置 {e}");
        projects.partial = true;
    }
    let fields = columns(&db, "threads")?;
    let [cwd, project] = ["cwd", "project_id"].map(|k| if fields.contains(k) { k } else { "NULL" });
    let mut stmt = db.prepare(&format!(
        "SELECT id,{cwd},{project} FROM threads WHERE updated_at>=?"
    ))?;
    let mut rows = stmt.query([since])?;
    while let Some(row) = rows.next()? {
        let id: String = row.get(0)?;
        if let Some(pair) = projects.assign(
            &id,
            &row.get::<_, String>(1).unwrap_or_default(),
            &row.get::<_, String>(2).unwrap_or_default(),
        ) {
            map.insert(key(&id), pair);
        }
    }
    Ok(projects.partial)
}

pub fn prepare(
    db: &Connection,
    home: &Path,
    snapshot: &Snapshot,
    now: f64,
) -> Result<(HashMap<String, String>, bool)> {
    let mut map = snapshot.paired_projects.clone();
    let partial = local(home, db::midnight(now, 14)?, &mut map).unwrap_or_else(|e| {
        eprintln!("本机项目不可用 {e}");
        true
    });
    db.execute("DELETE FROM session_projects", [])?;
    let mut stmt = db.prepare_cached("INSERT INTO session_projects VALUES(?,?)")?;
    let mut names: HashMap<String, String> = [("unknown".into(), "未识别项目".into())].into();
    for (session, (id, name)) in map {
        stmt.execute(params![session, id])?;
        names.insert(id, name);
    }
    let mut counts = HashMap::new();
    for name in names.values() {
        *counts.entry(name.to_lowercase()).or_insert(0) += 1;
    }
    for (id, name) in &mut names {
        if id != "unknown" && counts[&name.to_lowercase()] > 1 {
            *name = format!("{name} · {}", &id[..6]);
        }
    }
    Ok((names, partial))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn explicit_assignments_win_and_the_directory_itself_never_leaves_the_reader() {
        let mut projects = Projects::default();
        projects.names.insert("p".into(), "/secret/project".into());
        projects.assignments.insert("a".into(), "p".into());
        projects.unassigned.insert("b".into());
        assert_eq!(projects.assign("a", "/tmp", "").unwrap().1, "project");
        assert!(projects.assign("b", "/tmp", "p").is_none());
        assert_eq!(
            projects.assign("c", r"\\?\C:\Data\Work", "").unwrap().0,
            projects.assign("d", "C:/data/work", "").unwrap().0
        );
    }
}
