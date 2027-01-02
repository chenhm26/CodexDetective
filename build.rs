//! Compile the same application icon as the legacy Windows host.
use std::{
    env, fs,
    path::{Path, PathBuf},
    process::Command,
};

// Recent MinGW GCC drivers add default-manifest.o even when windres already
// supplied RT_MANIFEST #1. Keep all other end files, including the CRT, intact.
fn use_app_manifest(dir: &Path) {
    let gcc = env::var_os("RUSTC_LINKER").unwrap_or_else(|| "gcc".into());
    let Ok(output) = Command::new(gcc).arg("-dumpspecs").output() else {
        return;
    };
    let text = String::from_utf8_lossy(&output.stdout);
    let mut lines = text.lines();
    let _ = lines.find(|s| *s == "*endfile:");
    if let Some(spec) = lines.next() {
        let driver_manifest = "%{!shared:%:if-exists(default-manifest.o%s)}";
        if !spec.contains(driver_manifest) {
            return;
        }
        let path = dir.join("detective.specs");
        fs::write(
            &path,
            format!("*endfile:\n{}\n\n", spec.replace(driver_manifest, "")),
        )
        .expect("写入应用专用链接选项失败");
        println!(
            "cargo:rustc-link-arg-bin=codex-detective=-specs={}",
            path.display()
        );
    }
}
fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    if env::var_os("CARGO_FEATURE_DESKTOP").is_none() {
        return;
    }
    println!("cargo:rerun-if-changed=preview/exports/desktop.html");
    println!("cargo:rerun-if-changed=preview/public");
    assert!(
        std::path::Path::new("preview/exports/desktop.html").is_file(),
        "请先执行 npm --prefix preview ci 和 npm --prefix preview run offline"
    );
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }
    println!("cargo:rerun-if-changed=assets/detective.ico");
    println!("cargo:rerun-if-changed=desktop/windows/app.manifest");
    let dir = PathBuf::from(env::var_os("OUT_DIR").expect("OUT_DIR"));
    let rc = dir.join("detective.rc");
    let msvc = env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc");
    // Older portable updaters only replace the main executable and _internal.
    // GNU links the WebView2 loader dynamically. Resolve it in that private assembly.
    let manifest = if !msvc && env::var("PROFILE").as_deref() == Ok("release") {
        use_app_manifest(&dir);
        let path = fs::canonicalize("desktop/windows/app.manifest").expect("找不到应用清单");
        let path = path
            .to_string_lossy()
            .trim_start_matches(r"\\?\")
            .replace('\\', "/");
        format!(r#"1 24 "{path}""#)
    } else {
        String::new()
    };
    let object = dir.join(if msvc { "detective.res" } else { "detective.o" });
    let ver = env!("CARGO_PKG_VERSION");
    let numeric = ver.replace('.', ",");
    let icon =
        fs::canonicalize("assets/detective.ico").expect("请先运行 windows/icon.ps1 生成应用图标");
    let file = icon
        .to_string_lossy()
        .trim_start_matches(r"\\?\")
        .replace('\\', "/");
    fs::write(
        &rc,
        format!(
            r#"#pragma code_page(65001)
1 ICON "{file}"
{manifest}
1 VERSIONINFO
FILEVERSION {numeric},0
PRODUCTVERSION {numeric},0
FILEOS 0x40004L
FILETYPE 1
BEGIN
  BLOCK "StringFileInfo"
  BEGIN
    BLOCK "080404B0"
    BEGIN
      VALUE "ProductName", "Codex 侦探姬\0"
      VALUE "FileDescription", "Codex 侦探姬 · 会话监控\0"
      VALUE "InternalName", "CodexDetective\0"
      VALUE "OriginalFilename", "CodexDetective.exe\0"
      VALUE "FileVersion", "{ver}\0"
      VALUE "ProductVersion", "{ver}\0"
    END
  END
  BLOCK "VarFileInfo"
  BEGIN
    VALUE "Translation", 0x0804,1200
  END
END
"#
        ),
    )
    .expect("写入版本信息失败");
    let result = if msvc {
        Command::new("rc.exe")
            .args(["/nologo", "/fo"])
            .arg(&object)
            .arg(&rc)
            .status()
    } else {
        Command::new("windres")
            .args(["--codepage=65001", "-O", "coff", "-i"])
            .arg(&rc)
            .arg("-o")
            .arg(&object)
            .status()
    };
    assert!(
        result.expect("找不到 Windows 资源编译器").success(),
        "无法生成 Windows 图标"
    );
    println!(
        "cargo:rustc-link-arg-bin=codex-detective={}",
        object.display()
    );
}
