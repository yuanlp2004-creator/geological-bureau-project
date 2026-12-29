//! Signed Windows updates. The webview cannot supply a URL, public key, executable or path.
use crate::{stop_sidecar, validate_stop_confirmation, ExitState, SidecarState};
use futures_util::future::{AbortHandle, Abortable};
use reqwest::{redirect, Client, Url};
use std::{io::Write, sync::Mutex, time::Duration};
use tauri::{AppHandle, Emitter, Manager, State};
use tauri_plugin_dialog::DialogExt;
use tauri_plugin_updater::{Update, UpdaterExt};

const MANIFEST_LIMIT: usize = 64 * 1024;
const PACKAGE_LIMIT: usize = 512 * 1024 * 1024;
const NETWORK_ERROR: &str = "无法连接更新服务，请检查网络后重试";
const INVALID: &str = "更新信息无效，请联系管理员";
const EXPIRED: &str = "更新已变化，请重新检查";

#[derive(Default)]
pub(crate) struct UpdateState {
    download: Mutex<Option<(String, AbortHandle)>>,
    ready: Mutex<Option<Staged>>,
}

struct Staged {
    id: String,
    release: Update,
    bytes: Vec<u8>,
}

#[derive(serde::Serialize)]
pub(crate) struct Offer {
    version: String,
    notes: String,
    installed: bool,
}

fn installed() -> bool {
    std::env::current_exe().is_ok_and(|exe| exe.with_file_name("uninstall.exe").is_file())
}

fn allowed(url: &Url, local_review: bool) -> bool {
    url.username().is_empty()
        && url.password().is_none()
        && url.fragment().is_none()
        && if local_review {
            url.scheme() == "http" && url.host_str() == Some("127.0.0.1")
        } else {
            url.scheme() == "https" && url.host().is_some()
        }
}

fn client(local: bool, seconds: u64) -> Result<Client, String> {
    let mut builder = Client::builder()
        .redirect(redirect::Policy::none())
        .connect_timeout(Duration::from_secs(6))
        .read_timeout(Duration::from_secs(45))
        .timeout(Duration::from_secs(seconds));
    if local {
        builder = builder.no_proxy();
    }
    builder.build().map_err(|_| NETWORK_ERROR.into())
}

async fn fetch(url: Url, limit: usize, progress: Option<&AppHandle>) -> Result<Vec<u8>, String> {
    let mut response = client(
        url.scheme() == "http",
        if progress.is_some() { 1800 } else { 12 },
    )?
    .get(url)
    .send()
    .await
    .map_err(|_| NETWORK_ERROR)?;
    if response.status() == 204 && progress.is_none() {
        return Ok(Vec::new());
    }
    if response.status() != 200 {
        return Err(NETWORK_ERROR.into());
    }
    let total = response.content_length();
    if total.is_some_and(|size| size > limit as u64) {
        return Err(INVALID.into());
    }
    let mut data = Vec::new();
    let mut last = 0;
    while let Some(chunk) = response.chunk().await.map_err(|_| NETWORK_ERROR)? {
        if chunk.len() > limit - data.len() {
            return Err(INVALID.into());
        }
        data.extend_from_slice(&chunk);
        if let Some(app) = progress {
            if data.len() - last >= 512 * 1024 || total == Some(data.len() as u64) {
                last = data.len();
                let _ = app.emit("update-progress", (last, total));
            }
        }
    }
    if data.is_empty() {
        return Err(INVALID.into());
    }
    Ok(data)
}

async fn latest(app: &AppHandle) -> Result<Option<Update>, String> {
    let config = &app.config().plugins.0["updater"];
    let Some(endpoint) = config["endpoints"][0].as_str().filter(|_| {
        config["pubkey"]
            .as_str()
            .is_some_and(|key| !key.trim().is_empty())
    }) else {
        return Err("此版本尚未配置更新服务".into());
    };
    let url = Url::parse(endpoint).map_err(|_| INVALID)?;
    let local = config["dangerousInsecureTransportProtocol"] == true
        && app.config().identifier.ends_with(".updatereview");
    if !allowed(&url, local) {
        return Err(INVALID.into());
    }
    let manifest = fetch(url, MANIFEST_LIMIT, None).await?;
    if manifest.is_empty() {
        return Ok(None);
    }
    // Restore from bounded bytes. Tauri selects Windows x64, compares versions and
    // requires the installer's trusted signature to bind the announced version.
    let updater = app
        .updater_builder()
        .version_comparator(|current, remote| remote.version.cmp_precedence(&current).is_gt())
        .build()
        .map_err(|_| INVALID)?;
    let release = updater
        .restore_update(serde_json::from_slice(&manifest).map_err(|_| INVALID)?)
        .map_err(|_| INVALID)?;
    if let Some(item) = &release {
        if !allowed(&item.download_url, local)
            || item.signature.trim().is_empty()
            || item.version.len() > 48
            || item.body.as_ref().is_some_and(|s| s.len() > 12000)
        {
            return Err(INVALID.into());
        }
    }
    Ok(release)
}

#[tauri::command]
pub(crate) async fn check_update(app: AppHandle) -> Result<Option<Offer>, String> {
    Ok(latest(&app).await?.map(|item| Offer {
        version: item.version,
        notes: item.body.unwrap_or_default(),
        installed: installed(),
    }))
}

async fn download(app: &AppHandle, version: String, id: String) -> Result<Staged, String> {
    let release = latest(app)
        .await?
        .filter(|item| item.version == version)
        .ok_or(EXPIRED)?;
    let bytes = fetch(release.download_url.clone(), PACKAGE_LIMIT, Some(app)).await?;
    release
        .verify(&bytes)
        .map_err(|_| "更新包签名或版本校验失败，已拒绝安装")?;
    if !bytes.starts_with(b"MZ") {
        return Err("更新包不是 Windows 安装程序".into());
    }
    Ok(Staged { id, release, bytes })
}

#[tauri::command]
pub(crate) async fn stage_update(
    app: AppHandle,
    version: String,
    id: String,
) -> Result<(), String> {
    let state = app.state::<UpdateState>();
    let (handle, registration) = AbortHandle::new_pair();
    {
        let mut active = state.download.lock().unwrap();
        if let Some((_, previous)) = active.replace((id.clone(), handle)) {
            previous.abort();
        }
        state.ready.lock().unwrap().take();
    }
    let result = Abortable::new(download(&app, version, id.clone()), registration).await;
    let mut active = state.download.lock().unwrap();
    active.take_if(|(key, _)| *key == id).ok_or(EXPIRED)?;
    *state.ready.lock().unwrap() = Some(result.map_err(|_| EXPIRED)??);
    Ok(())
}

#[tauri::command]
pub(crate) fn discard_update(state: State<'_, UpdateState>, id: String) {
    if let Some((_, task)) = state
        .download
        .lock()
        .unwrap()
        .take_if(|(key, _)| *key == id)
    {
        task.abort();
    }
    state.ready.lock().unwrap().take_if(|item| item.id == id);
}

async fn prepare_install(app: &AppHandle, token: &str) -> Result<(), String> {
    let config = app
        .state::<SidecarState>()
        .0
        .lock()
        .unwrap()
        .exit_config()
        .ok_or("配对服务不可用，已取消安装")?;
    let response = client(true, 180)?
        .post(format!("{}/api/v1/devices/prepare-update", config.api_base))
        .query(&[("version", app.package_info().version.to_string())])
        .header("X-GeoSpectrum-Process-Key", config.process_key)
        .bearer_auth(token)
        .send()
        .await
        .map_err(|_| "本地服务未确认停机，已取消安装")?;
    if !response.status().is_success() {
        return Err("无法确认版本或维护权限，请检查登录状态和配对程序".into());
    }
    validate_stop_confirmation(&response.text().await.map_err(|_| "未收到设备停止回执")?)
}

fn save_installer(app: &AppHandle, staged: Staged) -> Result<String, String> {
    let path = app
        .path()
        .download_dir()
        .map_err(|_| "找不到下载目录")?
        .join(format!(
            "GeoSpectrum_{}_x64-setup.exe",
            staged.release.version
        ));
    let mut file = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&path)
        .map_err(|_| "无法保存，请检查下载目录权限及是否已有同名安装包")?;
    if file
        .write_all(&staged.bytes)
        .and_then(|_| file.sync_all())
        .is_err()
    {
        drop(file);
        let _ = std::fs::remove_file(&path);
        return Err("保存失败，请检查剩余空间".into());
    }
    Ok(path.to_string_lossy().into_owned())
}

fn install_after_confirmation(
    exit: &Mutex<ExitState>,
    confirmation: Result<(), String>,
    install: impl FnOnce(),
) -> Result<(), String> {
    if let Err(error) = confirmation {
        *exit.lock().unwrap() = ExitState::Idle;
        return Err(error);
    }
    install();
    Ok(())
}

#[tauri::command]
pub(crate) async fn finish_update(
    app: AppHandle,
    id: String,
    install: bool,
    token: String,
) -> Result<String, String> {
    let staged = app
        .state::<UpdateState>()
        .ready
        .lock()
        .unwrap()
        .take_if(|item| item.id == id)
        .ok_or(EXPIRED)?;
    if !install {
        return save_installer(&app, staged);
    }
    if !installed() {
        return Err("便携版请保存安装包后手动安装".into());
    }
    let exit = app.state::<Mutex<ExitState>>();
    if !exit.lock().unwrap().begin() {
        return Err("正在退出软件".into());
    }
    install_after_confirmation(&exit, prepare_install(&app, &token).await, || {
        // The Windows updater exits the process directly, bypassing RunEvent::Exit.
        stop_sidecar(&app);
        if staged.release.install(staged.bytes).is_err() {
            app.dialog()
                .message("安装程序启动失败，将重新打开当前版本。")
                .title("软件更新")
                .blocking_show();
            *exit.lock().unwrap() = ExitState::Authorized;
            app.restart();
        }
    })?;
    Ok(String::new())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn failed_update_check_keeps_the_backend_running_and_permits_retry() {
        let exit = Mutex::new(ExitState::Idle);
        for confirmation in [
            validate_stop_confirmation(r#"{"safe_to_exit":false}"#),
            validate_stop_confirmation("partial"),
            Err("timeout".into()),
        ] {
            assert!(exit.lock().unwrap().begin());
            let result = install_after_confirmation(&exit, confirmation.clone(), || {
                panic!("must not stop the backend or install without confirmation");
            });
            assert_eq!(result, confirmation);
            assert!(matches!(*exit.lock().unwrap(), ExitState::Idle));
        }
        assert!(exit.lock().unwrap().begin());
        let confirmed = validate_stop_confirmation(r#"{"safe_to_exit":true,"errors":[]}"#);
        let mut installed = false;
        install_after_confirmation(&exit, confirmed, || {
            assert!(!exit.lock().unwrap().begin());
            installed = true;
        }).unwrap();
        assert!(installed);
    }

    #[test]
    fn release_urls_require_https_and_review_is_loopback_only() {
        let valid = |url, local| allowed(&Url::parse(url).unwrap(), local);
        assert!(valid("https://updates.example.com/latest.json", false));
        assert!(!valid("https://user@example.com/a", false));
        assert!(!valid("http://127.0.0.1:8090/a", false));
        assert!(valid("http://127.0.0.1:8090/a", true));
        assert!(!valid("http://127.0.0.1.example.com/a", true));
        assert!(!valid("file:///c:/foo.exe", false));
    }
}
