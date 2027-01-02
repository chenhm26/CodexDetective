#![cfg_attr(windows, windows_subsystem = "windows")]

#[cfg(not(target_os = "macos"))]
fn main() -> std::process::ExitCode {
    if let Err(error) = codex_detective::update::helper() {
        eprintln!("无法应用更新 {error}");
        return std::process::ExitCode::FAILURE;
    }
    std::process::ExitCode::SUCCESS
}
#[cfg(target_os = "macos")]
fn main() {
    eprintln!("Mac 的应用替换由主程序完成。");
}
