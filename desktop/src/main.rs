#![cfg_attr(windows, windows_subsystem = "windows")]
mod native;

fn main() -> std::process::ExitCode {
    if let Err(err) = native::run() {
        eprintln!("Codex 侦探姬未能启动 {err:#}");
        if std::env::args_os().len() == 1 {
            rfd::MessageDialog::new()
                .set_title("Codex 侦探姬")
                .set_level(rfd::MessageLevel::Error)
                .set_description(format!("无法打开监控窗口。\n{err}"))
                .show();
        }
        return std::process::ExitCode::FAILURE;
    }
    std::process::ExitCode::SUCCESS
}
