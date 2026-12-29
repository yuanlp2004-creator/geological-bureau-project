#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

//! GeoSpectrum 桌面边界：启动和停止本地 API sidecar，只暴露运行时握手与
//! 已校验的文件保存命令，并将后端限制在 IPv4 回环地址。
//! 项目根目录的《项目阅读指南.md》说明了该边界与 Python、React 层的关系。

use std::net::TcpListener;
use std::path::Path;
use std::sync::Mutex;
use std::io::{Read, Write};
use std::time::Duration;
use tauri::{Manager, RunEvent};
use tauri_plugin_dialog::DialogExt;
mod open_location;
mod sidecar;
mod updater;
use updater::{check_update, stage_update, finish_update, discard_update, UpdateState};
use open_location::OpenLocation;
use sidecar::{retry_backend_start, runtime_config, Sidecar, SidecarState};

struct OpenLocationState(Mutex<OpenLocation>);
#[derive(Default)]
enum ExitState {
    #[default]
    Idle,
    Checking,
    Authorized,
}

impl ExitState {
    fn begin(&mut self) -> bool {
        if !matches!(self, Self::Idle) {
            return false;
        }
        *self = Self::Checking;
        true
    }
}

#[derive(Clone, serde::Serialize)]
struct RuntimeConfig {
    api_base: String,
    process_key: String,
}

const MAX_EXPORT_BYTES: usize = 64 * 1024 * 1024;

fn write_export_file(path: &Path, bytes: &[u8]) -> Result<(), String> {
    publish_export(path, |file| file.write_all(bytes))
        .map_err(|error| if error.kind() == std::io::ErrorKind::AlreadyExists {
            "已有同名文件，请更换文件名以保留原件".to_string()
        } else {
            format!("无法保存文件：{error}")
        })
}

// A PDT or MTD target may be an original SpecDirect file. Never replace it, even if
// another process creates it after the save dialog returns.
#[cfg(windows)]
fn publish_new(temporary: &Path, path: &Path) -> std::io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::MoveFileW;
    let wide = |p: &Path| p.as_os_str().encode_wide().chain([0]).collect::<Vec<_>>();
    let (from, to) = (wide(temporary), wide(path));
    // SAFETY: both buffers are NUL-terminated and live for the entire call.
    if unsafe { MoveFileW(from.as_ptr(), to.as_ptr()) } == 0 {
        return Err(std::io::Error::last_os_error());
    }
    Ok(())
}

#[cfg(not(windows))]
fn publish_new(temporary: &Path, path: &Path) -> std::io::Result<()> {
    std::fs::hard_link(temporary, path)?;
    std::fs::remove_file(temporary)
}

// Keep the user's previous export intact until the new one has been written
// and flushed. A sibling temporary file keeps the final rename on one volume.
fn publish_export(
    path: &Path,
    write: impl FnOnce(&mut std::fs::File) -> std::io::Result<()>,
) -> std::io::Result<()> {
    let temporary = path.with_file_name(format!(".geospectrum-{}.tmp", uuid::Uuid::new_v4()));
    let mut file = std::fs::OpenOptions::new().write(true).create_new(true).open(&temporary)?;
    let written = write(&mut file).and_then(|()| file.sync_all());
    drop(file);
    let result = written.and_then(|()| {
        if path.extension().is_some_and(|ext| ext.eq_ignore_ascii_case("pdt") || ext.eq_ignore_ascii_case("mtd")) {
            publish_new(&temporary, path)
        } else {
            std::fs::rename(&temporary, path)
        }
    });
    if result.is_err() {
        let _ = std::fs::remove_file(&temporary);
    }
    result
}

fn validate_export(file_name: &str, content_type: &str, bytes: &[u8]) -> Result<String, String> {
    // 显示原生对话框前先校验调用方可控的元数据。
    // 目录由用户选择，WebView 只能提供安全的叶子文件名。
    let trimmed = file_name.trim();
    let leaf_name = Path::new(trimmed)
        .file_name()
        .and_then(|value| value.to_str())
        .ok_or_else(|| "文件名无效".to_string())?;
    if trimmed.is_empty()
        || leaf_name != trimmed
        || matches!(trimmed, "." | "..")
        || trimmed.chars().any(|value| value.is_control() || "<>:\"/\\|?*".contains(value))
    {
        return Err("文件名必须是不含目录和保留字符的叶子名称".to_string());
    }
    let extension = Path::new(trimmed)
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    if !matches!(extension.as_str(), "pdf" | "csv" | "json" | "pdt" | "mtd" | "xls" | "xlsx" | "txt" | "log" | "sam") {
        return Err("只允许保存 PDF、CSV、TXT、LOG、SAM、JSON、PDT、MTD、XLS 或 XLSX 文件".to_string());
    }
    if bytes.is_empty() || bytes.len() > MAX_EXPORT_BYTES {
        return Err("文件内容为空或超过 64 MiB 限制".to_string());
    }
    if extension == "pdf" && !bytes.starts_with(b"%PDF-") {
        return Err("PDF 文件头无效".to_string());
    }
    if extension == "pdt" {
        #[derive(serde::Deserialize)]
        struct IntensityHeader { format: String, run_id: u64 }
        if content_type != "application/json" || !serde_json::from_slice::<IntensityHeader>(bytes)
            .is_ok_and(|header| header.format == "geospectrum-intensity-v1" && header.run_id > 0)
        {
            return Err("PDT 文件必须是新版强度快照".to_string());
        }
    }
    if extension == "mtd" {
        #[derive(serde::Deserialize)]
        struct MethodHeader { format: String, scope: String, methods: Vec<serde::de::IgnoredAny> }
        if content_type != "application/json" || !serde_json::from_slice::<MethodHeader>(bytes)
            .is_ok_and(|header| header.format == "geospectrum-method-v1"
                && matches!(header.scope.as_str(), "method" | "library") && !header.methods.is_empty())
        {
            return Err("MTD 文件必须是新版方法或方法库备份".to_string());
        }
    }
    Ok(extension)
}

#[tauri::command]
async fn save_export_file(
    app: tauri::AppHandle,
    file_name: String,
    content_type: String,
    bytes: Vec<u8>,
) -> Result<Option<String>, String> {
    let extension = validate_export(&file_name, &content_type, &bytes)?;
    let selected = app
        .dialog()
        .file()
        .set_title("保存 GeoSpectrum 文件")
        .set_file_name(file_name)
        .add_filter("GeoSpectrum 导出", &[extension.as_str()])
        .blocking_save_file();
    let Some(selected) = selected else {
        return Ok(None);
    };
    let path = selected
        .into_path()
        .map_err(|error| format!("无法解析保存路径：{error}"))?;
    if !path.extension().is_some_and(|ext| ext.eq_ignore_ascii_case(&extension)) {
        return Err(format!("请保留 .{extension} 文件后缀"));
    }
    write_export_file(&path, &bytes)?;
    Ok(Some(path.to_string_lossy().into_owned()))
}

fn pick_directory(app: tauri::AppHandle, title: &str, directory: Option<&Path>) -> Result<Option<String>, String> {
    let mut dialog = app.dialog().file().set_title(title);
    if let Some(path) = directory.filter(|path| path.is_dir()) { dialog = dialog.set_directory(path); }
    let selected = dialog.blocking_pick_folder();
    selected.map(|value| value.into_path()
        .map(|path| path.to_string_lossy().into_owned())
        .map_err(|error| format!("无法读取目录路径：{error}"))).transpose()
}

#[tauri::command]
async fn select_backup_directory(app: tauri::AppHandle) -> Result<Option<String>, String> {
    pick_directory(app, "选择备份目录", None)
}

#[tauri::command]
async fn select_data_directory(app: tauri::AppHandle) -> Result<Option<String>, String> {
    pick_directory(app, "选择数据保存位置", None)
}

#[tauri::command]
async fn open_sample_directory(app: tauri::AppHandle) -> Result<(), String> {
    let state = app.state::<OpenLocationState>();
    let folder = state.0.lock().map_err(|_| "文件目录状态不可用")?.sample_directory()?;
    let windows = std::env::var_os("SystemRoot").ok_or("无法定位资源管理器")?;
    std::process::Command::new(Path::new(&windows).join("explorer.exe"))
        .arg(folder).spawn().map_err(|_| "无法打开样品文件夹")?;
    Ok(())
}

#[tauri::command]
async fn select_legacy_directory(app: tauri::AppHandle) -> Result<Option<String>, String> {
    let state = app.state::<OpenLocationState>();
    let mut location = state.0.lock().map_err(|_| "文件目录状态不可用")?;
    let mut dialog = app.dialog().file().set_title("选择程序或数据目录");
    if let Some(directory) = location.directory() { dialog = dialog.set_directory(directory); }
    let selected = dialog.blocking_pick_folder().map(|value| value.into_path()
        .map_err(|error| format!("无法读取目录路径：{error}"))).transpose()?;
    location.remember(selected.as_deref());
    Ok(selected.map(|path| path.to_string_lossy().into_owned()))
}

#[tauri::command]
async fn select_legacy_files(app: tauri::AppHandle, extensions: Vec<String>, multiple: bool, work_directory: Option<String>) -> Result<Vec<String>, String> {
    let allowed = ["mtd", "cdt", "cmt", "edt", "wdt", "pdt", "dat", "sam", "txt", "gsamp", "gint", "gres", "json"];
    if extensions.is_empty() || extensions.iter().any(|ext| !allowed.contains(&ext.as_str())) {
        return Err("不支持的文件类型".to_string());
    }
    let filters: Vec<&str> = extensions.iter().map(String::as_str).collect();
    select_files(&app, &filters, multiple, work_directory.map(std::path::PathBuf::from))
}

fn select_files(app: &tauri::AppHandle, extensions: &[&str], multiple: bool, work_directory: Option<std::path::PathBuf>) -> Result<Vec<String>, String> {
    let state = app.state::<OpenLocationState>();
    let mut location = state.0.lock().map_err(|_| "文件目录状态不可用")?;
    let filter = if work_directory.is_some() { "工作文件及兼容数据" } else { "兼容数据文件" };
    let mut dialog = app.dialog().file().set_title("打开文件").add_filter(filter, extensions);
    if let Some(directory) = work_directory.filter(|path| path.is_dir()).or_else(|| location.directory()) {
        dialog = dialog.set_directory(directory);
    }
    let selected = if multiple { dialog.blocking_pick_files().unwrap_or_default() }
        else { dialog.blocking_pick_file().into_iter().collect() };
    let paths: Vec<std::path::PathBuf> = selected.into_iter().map(|file| file.into_path()
        .map_err(|error| format!("无法读取文件路径：{error}"))).collect::<Result<_, _>>()?;
    location.remember(paths.last().map(|path| path.as_path()));
    Ok(paths.into_iter()
        .map(|path| path.to_string_lossy().into_owned())
        .collect())
}

#[derive(serde::Serialize)]
struct SampleFile { name: String, bytes: Vec<u8>, last_modified: u64 }

const SAMPLE_FILE_EXTENSIONS: &[&str] = &["sam", "txt", "xlsx"];

#[tauri::command]
async fn select_sample_file(app: tauri::AppHandle) -> Result<Option<SampleFile>, String> {
    let paths = select_files(&app, SAMPLE_FILE_EXTENSIONS, false, None)?;
    let Some(selected) = paths.first() else { return Ok(None) };
    read_sample_file(Path::new(selected)).map(Some)
}

fn read_sample_file(path: &Path) -> Result<SampleFile, String> {
    let extension = path.extension().and_then(|value| value.to_str()).unwrap_or_default().to_ascii_lowercase();
    if !SAMPLE_FILE_EXTENSIONS.contains(&extension.as_str()) { return Err("请选择 Excel、SAM 或 TXT 样品号文件".into()); }
    let metadata = path.metadata().map_err(|error| format!("无法读取样品号文件：{error}"))?;
    let limit = if extension == "xlsx" { 5_000_000 } else { MAX_EXPORT_BYTES };
    if metadata.len() > limit as u64 { return Err("样品号文件过大".into()); }
    let bytes = std::fs::read(path).map_err(|error| format!("无法读取样品号文件：{error}"))?;
    if bytes.len() > limit { return Err("样品号文件过大".into()); }
    let last_modified = metadata.modified().ok()
        .and_then(|time| time.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|duration| duration.as_millis() as u64).unwrap_or(0);
    Ok(SampleFile { name: path.file_name().unwrap_or_default().to_string_lossy().into_owned(), bytes, last_modified })
}

fn reserve_loopback_port() -> Result<u16, std::io::Error> {
    let listener = TcpListener::bind(("127.0.0.1", 0))?;
    let port = listener.local_addr()?.port();
    drop(listener);
    Ok(port)
}

#[cfg(any(debug_assertions, test))]
fn parse_development_api_base(value: &str) -> Result<String, String> {
    let normalized = value.trim().trim_end_matches('/');
    let port = normalized
        .strip_prefix("http://127.0.0.1:")
        .ok_or_else(|| "GEOSPECTRUM_DEV_API_BASE must use http://127.0.0.1:<port>".to_string())?
        .parse::<u16>()
        .map_err(|_| "GEOSPECTRUM_DEV_API_BASE must contain a valid non-zero port".to_string())?;
    if port == 0 {
        return Err("GEOSPECTRUM_DEV_API_BASE must contain a valid non-zero port".to_string());
    }
    Ok(format!("http://127.0.0.1:{port}"))
}

#[cfg(debug_assertions)]
fn development_api_base() -> Result<Option<String>, String> {
    match std::env::var("GEOSPECTRUM_DEV_API_BASE") {
        Ok(value) => parse_development_api_base(&value).map(Some),
        Err(std::env::VarError::NotPresent) => Ok(None),
        Err(error) => Err(format!("unable to read GEOSPECTRUM_DEV_API_BASE: {error}")),
    }
}

#[cfg(not(debug_assertions))]
fn development_api_base() -> Result<Option<String>, String> {
    Ok(None)
}

fn stop_response(response: &str) -> Result<(), String> {
    let (headers, body) = response.split_once("\r\n\r\n").ok_or("设备停止响应不完整")?;
    let mut lines = headers.lines();
    let mut status = lines.next().unwrap_or("").split_ascii_whitespace();
    if !matches!(status.next(), Some("HTTP/1.1" | "HTTP/1.0")) || status.next() != Some("200") {
        return Err("本地服务未确认设备停止".into());
    }
    for (key, value) in lines.filter_map(|line| line.split_once(':')) {
        if key.eq_ignore_ascii_case("content-length") && value.trim().parse::<usize>() != Ok(body.len()) {
            return Err("设备停止响应不完整".into());
        }
    }
    validate_stop_confirmation(body)
}

fn validate_stop_confirmation(body: &str) -> Result<(), String> {
    #[derive(serde::Deserialize)]
    struct StopResponse {
        safe_to_exit: bool,
        #[serde(default)]
        errors: Vec<serde_json::Value>,
    }
    let result: StopResponse = serde_json::from_str(body).map_err(|_| "设备停止响应无效")?;
    if result.safe_to_exit && result.errors.is_empty() {
        Ok(())
    } else {
        let messages: Vec<_> = result.errors.iter()
            .filter_map(|error| error.get("message")?.as_str())
            .collect();
        Err(if messages.is_empty() { "未收到设备停止回执".into() } else { messages.join("\n") })
    }
}

fn prepare_device_exit(config: &RuntimeConfig) -> Result<(), String> {
    let address = config.api_base.strip_prefix("http://").ok_or("本地服务地址无效")?
        .parse::<std::net::SocketAddr>().map_err(|_| "本地服务地址无效")?;
    if !address.ip().is_loopback() { return Err("本地服务地址必须为回环地址".into()); }
    let mut stream = std::net::TcpStream::connect_timeout(&address, Duration::from_secs(2))
        .map_err(|_| "无法连接本地服务")?;
    stream.set_read_timeout(Some(Duration::from_secs(180))).map_err(|error| error.to_string())?;
    stream.set_write_timeout(Some(Duration::from_secs(2))).map_err(|error| error.to_string())?;
    write!(stream, "POST /api/v1/devices/prepare-exit HTTP/1.1\r\nHost: {}\r\nX-GeoSpectrum-Process-Key: {}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", address, config.process_key)
        .map_err(|error| error.to_string())?;
    const MAX_RESPONSE: usize = 65536;
    let mut response = String::new();
    stream.take((MAX_RESPONSE + 1) as u64).read_to_string(&mut response)
        .map_err(|_| "无法读取设备停止回执或等待超时")?;
    if response.len() > MAX_RESPONSE {
        return Err("设备停止响应超出长度限制".into());
    }
    stop_response(&response)
}

fn finish_desktop_exit(state: &Mutex<ExitState>, config: Option<&RuntimeConfig>, exit: impl FnOnce()) {
    // A failed stop request is diagnostic on window close. Installation requires confirmation.
    if let Some(config) = config {
        if let Err(error) = prepare_device_exit(config) {
            eprintln!("GeoSpectrum device cleanup: {error}");
        }
    }
    *state.lock().unwrap() = ExitState::Authorized;
    exit();
}

fn request_safe_exit(app: &tauri::AppHandle) {
    if !app.state::<Mutex<ExitState>>().lock().unwrap().begin() {
        return;
    }
    let handle = app.clone();
    let config = app.state::<SidecarState>().0.lock().unwrap().exit_config();
    std::thread::spawn(move || {
        let state = handle.state::<Mutex<ExitState>>();
        finish_desktop_exit(&state, config.as_ref(), || handle.exit(0));
    });
}

fn stop_sidecar(app: &tauri::AppHandle) {
    if let Some(state) = app.try_state::<SidecarState>() {
        state.0.lock().unwrap().stop();
    }
}

fn main() {
    let development_api_base =
        development_api_base().expect("invalid GeoSpectrum development API base");
    tauri::Builder::default()
        .manage(SidecarState(Mutex::new(Sidecar::new(development_api_base))))
        .manage(Mutex::new(ExitState::default()))
        .manage(UpdateState::default())
        .invoke_handler(tauri::generate_handler![runtime_config, retry_backend_start, save_export_file, select_backup_directory, select_data_directory, select_legacy_directory, select_legacy_files, select_sample_file,
            open_sample_directory, check_update, stage_update, finish_update, discard_update])
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.show();
                let _ = window.set_focus();
            }
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_shell::init())
        .setup(|app| {
            let explicit_data_dir = std::env::var_os("SPECTRUM_DATA_DIR");
            let data_dir = match explicit_data_dir.as_ref() {
                Some(path) => std::path::PathBuf::from(path),
                None => app.path().app_local_data_dir()?,
            };
            let legacy = if explicit_data_dir.is_none() {
                Some(app.path().local_data_dir()?.join("GeoSpectrum"))
            } else {
                None
            };
            app.manage(OpenLocationState(Mutex::new(OpenLocation::load(&data_dir))));
            app.state::<SidecarState>().0.lock().unwrap().initialize(app.handle(), data_dir, legacy)?;
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building GeoSpectrum")
        .run(|app, event| match event {
            RunEvent::WindowEvent { label, event, .. }
                if label == "main"
                    && matches!(event, tauri::WindowEvent::CloseRequested { .. }) =>
            {
                if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                    api.prevent_close();
                    request_safe_exit(app);
                }
            }
            RunEvent::ExitRequested { api, .. } => {
                let state = app.state::<Mutex<ExitState>>();
                let authorized = matches!(*state.lock().unwrap(), ExitState::Authorized);
                if !authorized {
                    api.prevent_exit();
                    request_safe_exit(app);
                }
            }
            RunEvent::Exit => stop_sidecar(app),
            _ => {}
        });
}

#[cfg(test)]
mod tests {
    use super::{finish_desktop_exit, parse_development_api_base, read_sample_file, stop_response,
                validate_export, write_export_file, ExitState, RuntimeConfig, MAX_EXPORT_BYTES};
    use std::sync::Mutex;
    use uuid::Uuid;

    #[test]
    fn development_api_base_accepts_only_explicit_ipv4_loopback() {
        assert_eq!(
            parse_development_api_base(" http://127.0.0.1:8787/ ").unwrap(),
            "http://127.0.0.1:8787"
        );
        assert!(parse_development_api_base("http://localhost:8787").is_err());
        assert!(parse_development_api_base("http://192.168.1.10:8787").is_err());
        assert!(parse_development_api_base("https://127.0.0.1:8787").is_err());
        assert!(parse_development_api_base("http://127.0.0.1:0").is_err());
    }

    #[test]
    fn stop_response_requires_an_explicit_successful_confirmation() {
        assert!(stop_response("HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{\"safe_to_exit\":true,\"errors\":[]}").is_ok());
        assert!(stop_response("HTTP/1.1 200 OK\r\n\r\n{\"safe_to_exit\":false,\"errors\":[\"stop_unconfirmed\"]}").is_err());
        assert_eq!(stop_response("HTTP/1.1 200 OK\r\n\r\n{\"safe_to_exit\":false,\"errors\":[{\"code\":\"serial_stop_unconfirmed\",\"message\":\"未收到完整回传\"}]}"),
                   Err("未收到完整回传".into()));
        assert!(stop_response("HTTP/1.1 403 Forbidden\r\n\r\n{\"safe_to_exit\":true}").is_err());
        assert!(stop_response("HTTP/1.1 200 OK\r\n\r\n{}").is_err());
        assert!(stop_response("HTTP/1.1 200 OK\r\n\r\npartial").is_err());
        assert!(stop_response("HTTP/1.1 200\r\n\r\n{\"safe_to_exit\":true}").is_ok());
        assert!(stop_response("HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{\"safe_to_exit\":true}").is_err());
        assert!(stop_response("HTTP/1.1 200 OK\r\n\r\n{\"safe_to_exit\":\"true\"}").is_err());
        assert!(stop_response("HTTP/1.1 200 OK\r\n\r\n{\"safe_to_exit\":true,\"errors\":[{}]}").is_err());
        assert!(stop_response("HTTP/1.1 200 OK\r\n\r\n{\"safe_to_exit\":false,\"safe_to_exit\":true}").is_err());
    }

    #[test]
    fn window_close_waits_for_cleanup_then_exits_even_when_stop_is_unconfirmed() {
        use std::io::{BufRead, BufReader, Write};
        use std::net::TcpListener;

        for body in [r#"{"safe_to_exit":true}"#, r#"{"safe_to_exit":false}"#, "partial"] {
            let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
            let config = RuntimeConfig {
                api_base: format!("http://{}", listener.local_addr().unwrap()),
                process_key: "test-key".into(),
            };
            let state = Mutex::new(ExitState::Idle);
            assert!(state.lock().unwrap().begin());
            let mut exited = false;
            std::thread::scope(|scope| {
                scope.spawn(|| {
                    let (mut stream, _) = listener.accept().unwrap();
                    let headers: Vec<_> = BufReader::new(&stream).lines()
                        .map(Result::unwrap).take_while(|line| !line.is_empty()).collect();
                    assert_eq!(headers[0], "POST /api/v1/devices/prepare-exit HTTP/1.1");
                    assert!(headers.iter().any(|line| line == "X-GeoSpectrum-Process-Key: test-key"));
                    assert!(matches!(*state.lock().unwrap(), ExitState::Checking));
                    assert!(!state.lock().unwrap().begin());
                    write!(stream, "HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{body}").unwrap();
                });
                finish_desktop_exit(&state, Some(&config), || {
                    assert!(matches!(*state.lock().unwrap(), ExitState::Authorized));
                    exited = true;
                });
            });
            assert!(exited);
            assert!(!state.lock().unwrap().begin());
        }
    }

    #[test]
    fn window_close_also_exits_without_a_paired_server() {
        let state = Mutex::new(ExitState::Idle);
        assert!(state.lock().unwrap().begin());
        let mut exited = false;
        finish_desktop_exit(&state, None, || exited = true);
        assert!(exited);
        assert!(matches!(*state.lock().unwrap(), ExitState::Authorized));
    }

    #[test]
    fn export_validates_leaf_name_extension_size_and_pdf_header() {
        assert!(validate_export("curve.pdf", "application/pdf", b"%PDF-1.4\ncontent").is_ok());
        for name in ["", ".", "..", "../curve.pdf", "folder\\curve.pdf", "bad:name.pdf", "Cu\"10.pdf", "C\nu.pdf"] {
            assert!(validate_export(name, "application/pdf", b"%PDF-1.4\ncontent").is_err(), "{name:?}");
        }
        assert!(validate_export("curve.pdf", "application/pdf", b"not a pdf").is_err());
        assert!(validate_export("data.exe", "text/plain", b"data").is_err());
        assert!(validate_export("empty.csv", "text/csv", b"").is_err());
        let bytes = vec![0; MAX_EXPORT_BYTES + 1];
        assert!(validate_export("limit.csv", "text/csv", &bytes[..MAX_EXPORT_BYTES]).is_ok());
        assert!(validate_export("oversize.csv", "text/csv", &bytes).is_err());
    }

    #[test]
    fn pdt_export_accepts_only_intensity_json_and_never_replaces_originals() {
        let bytes = br#"{"run_id":1,"format":"geospectrum-intensity-v1"}"#;
        assert!(validate_export("a.PDT", "application/json", bytes).is_ok());
        assert!(validate_export("a.pdt", "text/plain", bytes).is_err());
        assert!(validate_export("a.pdt", "application/json", b"{}").is_err());
        assert!(validate_export("a.pdt", "application/json", b"s\nbinary").is_err());
        let path = std::env::temp_dir().join(format!("geospectrum-{}.PDT", Uuid::new_v4()));
        std::fs::write(&path, b"s\noriginal").unwrap();
        assert!(write_export_file(&path, bytes).is_err());
        assert_eq!(std::fs::read(&path).unwrap(), b"s\noriginal");
        std::fs::remove_file(&path).unwrap();
        write_export_file(&path, bytes).unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), bytes);
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn mtd_export_checks_method_format_and_preserves_existing_libraries() {
        let bytes = br#"{"format":"geospectrum-method-v1","scope":"library","methods":[{}]}"#;
        assert!(validate_export("a.MTD", "application/json", bytes).is_ok());
        assert!(validate_export("a.mtd", "text/plain", bytes).is_err());
        assert!(validate_export("a.mtd", "application/json", b"{}").is_err());
        assert!(validate_export("a.mtd", "application/json", b"Standard Jet DB").is_err());
        let path = std::env::temp_dir().join(format!("geospectrum-{}.MTD", Uuid::new_v4()));
        std::fs::write(&path, b"original").unwrap();
        assert!(write_export_file(&path, bytes).is_err());
        assert_eq!(std::fs::read(&path).unwrap(), b"original");
        std::fs::remove_file(&path).unwrap();
    }

    #[test]
    fn non_pdf_exports_accept_payloads_without_inspecting_content() {
        for extension in ["csv", "json", "xls", "xlsx", "txt", "log", "sam"] {
            let file_name = format!("export.{}", extension.to_ascii_uppercase());
            assert_eq!(
                validate_export(&file_name, "application/octet-stream", b"export\0bytes").unwrap(),
                extension
            );
        }
    }

    #[test]
    fn export_writer_persists_exact_bytes() {
        let path = std::env::temp_dir().join(format!(
            "geospectrum-export-{}.txt",
            Uuid::new_v4().as_simple()
        ));
        let content = b"GeoSpectrum export\r\n";
        validate_export("export.txt", "text/plain", content).unwrap();
        write_export_file(&path, content).unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), content);
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn failed_export_keeps_previous_file_and_cleans_partial_output() {
        use std::io::Write;
        let root = std::env::temp_dir().join(format!("geospectrum-export-{}", Uuid::new_v4()));
        std::fs::create_dir(&root).unwrap();
        let path = root.join("原始报告.txt");
        std::fs::write(&path, b"previous").unwrap();
        let result = super::publish_export(&path, |file| {
            file.write_all(b"partial")?;
            Err(std::io::Error::other("simulated write failure"))
        });
        assert!(result.is_err());
        assert_eq!(std::fs::read(&path).unwrap(), b"previous");
        assert_eq!(std::fs::read_dir(&root).unwrap().count(), 1);
        write_export_file(&path, b"complete").unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), b"complete");
        std::fs::remove_file(path).unwrap();
        std::fs::remove_dir(root).unwrap();
    }

    #[test]
    fn sample_reader_preserves_source_and_rejects_wrong_type_or_oversize() {
        let root = std::env::temp_dir().join(format!("geospectrum-sample-{}", Uuid::new_v4()));
        std::fs::create_dir(&root).unwrap();
        let path = root.join("样品.SAM");
        let bytes = "样品甲,2\r\n".as_bytes();
        std::fs::write(&path, bytes).unwrap();
        let before = path.metadata().unwrap().modified().unwrap();
        let file = read_sample_file(&path).unwrap();
        assert_eq!(file.name, "样品.SAM"); assert_eq!(file.bytes, bytes);
        assert_eq!(path.metadata().unwrap().modified().unwrap(), before);
        assert_eq!(file.last_modified, before.duration_since(std::time::UNIX_EPOCH).unwrap().as_millis() as u64);
        assert!(read_sample_file(&root.join("other.json")).is_err());
        std::fs::File::create(&path).unwrap().set_len(MAX_EXPORT_BYTES as u64 + 1).unwrap();
        assert!(read_sample_file(&path).is_err());
        std::fs::remove_dir_all(root).unwrap();
    }
}
