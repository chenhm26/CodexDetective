use super::Desktop;
use anyhow::{Context, Result, ensure};
use base64::{Engine, engine::general_purpose::STANDARD};
use codex_detective::{bridge::Request, files, session::text};
use serde_json::{Value, json};
use std::path::{Path, PathBuf};

struct Choice {
    title: &'static str,
    filter: &'static str,
    extensions: &'static [&'static str],
    name: Option<String>,
}

impl Choice {
    fn for_request(r: &Request) -> Result<Self> {
        Ok(match r.action.as_str() {
            "import" => Self {
                title: "导入回包",
                filter: "回包文件",
                extensions: &["json", "jsonl", "sse", "txt", "log"],
                name: None,
            },
            "export" => Self {
                title: "保存原始明细",
                filter: "CSV",
                extensions: &["csv"],
                name: Some("Codex侦探姬-原始明细.csv".into()),
            },
            "report.save" => {
                let format = text(&r.data, "format");
                let (filter, extensions): (_, &'static [&str]) = match format {
                    "csv" => ("CSV", &["csv"]),
                    "xlsx" => ("Excel", &["xlsx"]),
                    _ => anyhow::bail!("不支持的报表格式"),
                };
                Self {
                    title: "保存脱敏报表",
                    filter,
                    extensions,
                    name: Some(format!(
                        "Codex侦探姬-{}.{format}",
                        chrono::Local::now().format("%Y-%m-%d")
                    )),
                }
            }
            _ => anyhow::bail!("不支持的文件操作"),
        })
    }
}

impl Desktop {
    pub(super) fn choose_file(&mut self, request: Request) -> Result<()> {
        if self.checking {
            return self.file_chosen(request, None);
        }
        let choice = Choice::for_request(&request)?;
        #[cfg(not(target_os = "linux"))]
        {
            let dialog = rfd::FileDialog::new()
                .set_parent(&self.window)
                .set_title(choice.title)
                .add_filter(choice.filter, choice.extensions);
            let path = match choice.name {
                Some(name) => dialog.set_file_name(name).save_file(),
                None => dialog.pick_file(),
            };
            self.file_chosen(request, path)
        }
        #[cfg(target_os = "linux")]
        {
            use gtk::{FileChooserAction, FileChooserNative, FileFilter, ResponseType, prelude::*};
            use tao::platform::unix::WindowExtUnix;
            if self.picker.is_some() {
                return self.emit(
                    request.action == "report.save",
                    request.error("请先完成文件选择。"),
                );
            }
            // GTK already runs on Tao's thread. Never block it waiting for an idle callback.
            let action = if choice.name.is_some() {
                FileChooserAction::Save
            } else {
                FileChooserAction::Open
            };
            let dialog = FileChooserNative::new(
                Some(choice.title),
                Some(self.window.gtk_window()),
                action,
                None,
                None,
            );
            dialog.set_modal(true);
            dialog.set_local_only(true);
            let filter = FileFilter::new();
            filter.set_name(Some(choice.filter));
            for ext in choice.extensions {
                filter.add_pattern(&format!("*.{ext}"));
                filter.add_pattern(&format!("*.{}", ext.to_ascii_uppercase()));
            }
            dialog.add_filter(filter);
            if let Some(name) = choice.name {
                dialog.set_current_name(&name);
                dialog.set_do_overwrite_confirmation(true);
            }
            let proxy = self.proxy.clone();
            dialog.connect_response(move |dialog, response| {
                let path = if response == ResponseType::Accept {
                    dialog.filename()
                } else {
                    None
                };
                let _ = proxy.send_event(super::Event::FileChosen(path));
            });
            dialog.show();
            self.picker = Some((dialog, request));
            Ok(())
        }
    }

    pub(super) fn file_chosen(&self, r: Request, path: Option<PathBuf>) -> Result<()> {
        if r.action == "report.save" {
            let response = match save(path, &r, &self.paths.home) {
                Ok(saved) => r.result(json!(saved)),
                Err(err) => {
                    eprintln!("无法保存报表 {err}");
                    r.error("保存失败，请确认完整文件名、扩展名和写入权限。")
                }
            };
            return self.emit(true, response);
        }
        if path.is_none() {
            return self.send(r.result(Value::Null));
        }
        if let Some(error) = self.workers.submit(r, path) {
            self.send(error)?;
        }
        Ok(())
    }
}

fn write(path: &Path, home: &Path, format: &str, bytes: &[u8]) -> Result<()> {
    let folder = files::normal(&path.parent().context("缺少保存目录")?.canonicalize()?);
    ensure!(!folder.starts_with(home), "不能直接写入 Codex 数据目录");
    ensure!(
        match format {
            "csv" => bytes.starts_with(b"\xef\xbb\xbf\"") && std::str::from_utf8(bytes).is_ok(),
            "xlsx" =>
                bytes.starts_with(b"PK\x03\x04")
                    && bytes.windows(15).any(|w| w == b"xl/workbook.xml"),
            _ => false,
        },
        "报表格式无效"
    );
    match path.extension() {
        None => files::create_private(&path.with_extension(format), bytes)
            .context("不能覆盖自动补全扩展名的文件，请选择完整文件名"),
        Some(ext) if ext.eq_ignore_ascii_case(format) => files::save(path, bytes),
        _ => anyhow::bail!("扩展名与报表类型不符"),
    }
}
fn save(path: Option<PathBuf>, r: &Request, home: &Path) -> Result<bool> {
    let Some(path) = path else {
        return Ok(false);
    };
    let format = text(&r.data, "format");
    let bytes = STANDARD.decode(text(&r.data, "encoded"))?;
    write(&path, home, format, &bytes)?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cancelled_save_and_implicit_extension_do_not_replace_an_existing_file() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let home = dir.path().join("codex");
        let name = dir.path().join("月度");
        let csv = name.with_extension("csv");
        let data = b"\xef\xbb\xbf\"model\"";
        let r = Request {
            id: 1,
            action: "report.save".into(),
            data: json!({"format":"csv","encoded":STANDARD.encode(data)}),
        };
        assert!(!save(None, &r, &home)?);
        assert!(!csv.exists());
        assert!(save(Some(name.clone()), &r, &home)?);
        assert_eq!(std::fs::read(&csv)?, data);
        std::fs::write(&csv, b"preserve")?;
        assert!(save(Some(name), &r, &home).is_err());
        assert_eq!(std::fs::read(&csv)?, b"preserve");
        Ok(())
    }

    #[test]
    fn a_failed_export_keeps_the_previous_file() -> Result<()> {
        let folder = tempfile::tempdir()?;
        let home = folder.path().join("codex");
        let path = folder.path().join("report.csv");
        let bytes = b"\xef\xbb\xbf\"model\"";
        write(&path, &home, "csv", bytes)?;
        assert!(write(&path, &home, "xlsx", b"bad").is_err());
        assert_eq!(std::fs::read(path)?, bytes);
        Ok(())
    }
}
