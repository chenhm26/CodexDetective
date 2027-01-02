use super::*;
use crate::{digest, files::normal, health::Workspace};
use std::path::{Component, PathBuf};

fn name(path: &Path) -> String {
    path.file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .chars()
        .filter(|c| !c.is_control())
        .take(240)
        .collect()
}
pub fn selection(path: &Path) -> String {
    digest(&path.to_string_lossy())[..32].to_string()
}
pub(super) fn projects(activity: &Activity) -> Vec<Value> {
    activity
        .folders
        .iter()
        .take(8)
        .filter(|item| storage::local(&item.path).is_ok())
        .map(|item| json!({"name":name(&item.path),"selection":selection(&item.path)}))
        .collect()
}
fn guidance(path: &Path) -> Result<(&'static str, u64)> {
    for name in ["AGENTS.override.md", "AGENTS.md"] {
        match path.join(name).symlink_metadata() {
            Ok(meta) => {
                ensure!(
                    meta.is_file() && storage::ordinary(&meta),
                    "无法读取规则文件大小"
                );
                if meta.len() > 0 {
                    return Ok((name, meta.len()));
                }
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Err(e) => return Err(e.into()),
        }
    }
    Ok(("", 0))
}

fn chain(path: &Path) -> Result<Vec<&Path>> {
    storage::local(path)?;
    let mut result = vec![];
    for folder in path.ancestors().take(20) {
        result.push(folder);
        match folder.join(".git").symlink_metadata() {
            Ok(meta) if storage::ordinary(&meta) => {
                result.reverse();
                return Ok(result);
            }
            Ok(_) => anyhow::bail!("项目标记为链接"),
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Err(e) => return Err(e.into()),
        }
    }
    Ok(vec![path])
}

// Git worktree files may contain relative references. Normalize syntactically, then check
// every ancestor on the local drive before looking for index.lock. Never invoke Git.
fn metadata_path(root: &Path, value: &str) -> Result<PathBuf> {
    let joined = normal(&root.join(value));
    let mut result = PathBuf::new();
    for part in joined.components() {
        match part {
            Component::ParentDir => ensure!(result.pop(), "无效工作树目录"),
            Component::CurDir => (),
            _ => result.push(part),
        }
    }
    storage::local(&result)?;
    Ok(result)
}
fn tree(root: &Path, project: &Workspace, managed: bool) -> Result<Option<String>> {
    let marker = root.join(".git");
    let activity = format!(" · {} 个会话，{} 个未结束", project.count, project.active);
    let has_marker = match marker.symlink_metadata() {
        Ok(m) => m.is_file() && storage::ordinary(&m),
        Err(e) if e.kind() == io::ErrorKind::NotFound => false,
        Err(e) => return Err(e.into()),
    };
    if !has_marker {
        return Ok(managed.then(|| format!("{} · 目录存在{activity}", name(&project.path))));
    }
    let source = storage::read(&marker, 4096, false)?;
    let raw = std::str::from_utf8(source.bytes.as_deref().unwrap_or_default())?.trim();
    let Some(value) = raw.strip_prefix("gitdir: ") else {
        return Ok(None);
    };
    let data = metadata_path(root, value)?;
    let lock = match data.join("index.lock").symlink_metadata() {
        Ok(m) if m.is_file() && storage::ordinary(&m) => " · 存在索引锁，请先核对 Git 操作",
        Ok(_) => anyhow::bail!("索引锁不符合预期"),
        Err(e) if e.kind() == io::ErrorKind::NotFound => "",
        Err(e) => return Err(e.into()),
    };
    Ok(Some(format!(
        "{} · 工作树目录存在{activity}{lock}",
        name(root)
    )))
}

pub(super) fn inspect(
    home: &Path,
    activity: &Activity,
    settings: &toml::Table,
) -> Result<(Value, Value, Vec<String>)> {
    storage::local(home)?;
    let limit = settings
        .get("project_doc_max_bytes")
        .and_then(toml::Value::as_integer)
        .filter(|&n| n >= 0)
        .unwrap_or(32768) as u64;
    let (global, size) = guidance(home)?;
    let mut rules = vec![format!(
        "全局 · {} · {size} B",
        if global.is_empty() {
            "无规则"
        } else {
            global
        }
    )];
    let mut projects = vec![];
    let mut trees = vec![];
    let mut broken = false;
    let mut over = false;
    for project in activity.folders.iter().take(8) {
        let path = &project.path;
        if !storage::candidate(path) {
            continue;
        }
        let managed = path.starts_with(home.join("worktrees"));
        let folders = match chain(path) {
            Ok(chain) => chain,
            Err(e) if missing(&e) => {
                if managed {
                    broken = true;
                    trees.push(format!(
                        "{} · 最近的工作目录已移除 · {} 个会话，{} 个未结束",
                        name(path),
                        project.count,
                        project.active
                    ));
                }
                continue;
            }
            Err(_) => {
                rules.push(format!("{} · 无法核对", name(path)));
                continue;
            }
        };
        let root = folders[0];
        let short = name(root);
        if !short.is_empty() && !projects.contains(&short) {
            projects.push(short.clone());
        }
        let sources = folders
            .into_iter()
            .map(guidance)
            .collect::<Result<Vec<_>>>();
        if let Ok(files) = sources {
            let total = files
                .iter()
                .fold(0u64, |s, (_, len)| s.saturating_add(*len));
            over |= total > limit;
            let names = files
                .iter()
                .filter_map(|(s, _)| (!s.is_empty()).then_some(*s))
                .collect::<Vec<_>>()
                .join(" → ");
            let list = if names.is_empty() {
                "无项目规则"
            } else {
                &names
            };
            rules.push(format!("{} · {list} · {total} / {limit} B", name(path)));
        } else {
            rules.push(format!("{} · 无法核对", name(path)));
        }
        match tree(root, project, managed) {
            Ok(Some(info)) => trees.push(info),
            Ok(None) => (),
            Err(e) if missing(&e) => {
                trees.push(format!(
                    "{short} · 找不到 Git 元数据 · {} 个会话，{} 个未结束",
                    project.count, project.active
                ));
                broken = true;
            }
            Err(_) => trees.push(format!("{short} · 无法核对工作树目录")),
        }
    }
    let title = if over {
        "项目指令超限"
    } else if global.is_empty() {
        "未设全局规则"
    } else {
        global
    };
    let summary = if broken {
        "路径待核对".into()
    } else if trees.is_empty() {
        "近期未发现".into()
    } else {
        format!("{} 个工作树", trees.len())
    };
    Ok((
        finding(title, rules, over),
        finding(summary, trees, broken),
        projects,
    ))
}
