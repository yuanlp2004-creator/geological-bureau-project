//! Own the paired backend and consume its process lifecycle in Tauri.

use std::fs::{self, OpenOptions};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
#[cfg(windows)]
use std::sync::Arc;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter, Manager, State};
use tauri_plugin_shell::{process::{CommandChild, CommandEvent}, ShellExt};
use uuid::Uuid;

use crate::{reserve_loopback_port, ExitState, RuntimeConfig};

const MARKER_NAME: &str = "desktop-sidecar-state.json";
const LEASE_NAME: &str = "desktop-sidecar.lease";
const LIFECYCLE_EVENT: &str = "backend-lifecycle";
const READY_LINE: &[u8] = b"GEOSPECTRUM_SIDECAR_READY";

#[cfg(windows)]
mod windows_process {
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use windows_sys::Win32::{
        Foundation::{FILETIME, WAIT_OBJECT_0},
        System::Threading::{GetProcessTimes, OpenProcess, TerminateProcess, WaitForSingleObject,
            PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE, PROCESS_TERMINATE},
    };

    pub(super) struct Process(OwnedHandle);

    impl Process {
        pub(super) fn open(pid: u32, controllable: bool) -> Option<Self> {
            let extra = if controllable { PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE } else { 0 };
            let handle = unsafe { OpenProcess(PROCESS_SYNCHRONIZE | extra, 0, pid) };
            (!handle.is_null()).then(|| Self(unsafe { OwnedHandle::from_raw_handle(handle) }))
        }

        pub(super) fn birth(&self) -> Option<u64> {
            let [mut born, mut exited, mut kernel, mut user] = [FILETIME::default(); 4];
            let ok = unsafe { GetProcessTimes(self.0.as_raw_handle(), &mut born, &mut exited, &mut kernel, &mut user) };
            (ok != 0).then(|| (u64::from(born.dwHighDateTime) << 32) | u64::from(born.dwLowDateTime))
        }

        pub(super) fn wait(&self, millis: u32) -> bool {
            unsafe { WaitForSingleObject(self.0.as_raw_handle(), millis) == WAIT_OBJECT_0 }
        }

        pub(super) fn terminate(&self) {
            unsafe { TerminateProcess(self.0.as_raw_handle(), 1) };
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "snake_case")]
enum Phase {
    External,
    Starting,
    Recovering,
    Running,
    Blocked,
}

// A normal shutdown records "closed" and still needs the regular capture checks.
// Automatic worker restarts must stay on the active database.
fn startup_policy(phase: Phase, previous: Option<&str>) -> (bool, bool) {
    let reconcile = !matches!(previous, None | Some("idle"));
    let apply_location = phase == Phase::Starting && matches!(previous, None | Some("idle" | "closed"));
    (reconcile, apply_location)
}

#[derive(serde::Serialize, serde::Deserialize)]
struct Marker {
    generation: String,
    state: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    worker_pid: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    worker_birth: Option<u64>,
}

impl Marker {
    fn read(dir: &Path) -> std::io::Result<Option<Self>> {
        match fs::read(dir.join(MARKER_NAME)) {
            Ok(bytes) => serde_json::from_slice(&bytes).map(Some).map_err(std::io::Error::other),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(error) => Err(error),
        }
    }

    fn write(&self, dir: &Path) -> Result<(), String> {
        let temp = dir.join(format!("desktop-sidecar-state.{}.tmp", self.generation));
        fs::write(&temp, serde_json::to_vec(self).map_err(|error| error.to_string())?)
            .and_then(|_| fs::rename(&temp, dir.join(MARKER_NAME)))
            .map_err(|error| error.to_string())
    }
}

fn worker_has_exited(dir: &Path) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        // The Python worker owns a handle for its lifetime. An exclusive
        // open detects surviving freezer descendants without consulting a PID.
        OpenOptions::new().read(true).write(true).create(true).truncate(false).share_mode(0)
            .open(dir.join(LEASE_NAME)).is_ok()
    }
    #[cfg(not(windows))]
    {
        let _ = dir;
        false
    }
}

pub(crate) struct SidecarState(pub(crate) Mutex<Sidecar>);

pub(crate) struct Sidecar {
    directory: Option<PathBuf>,
    state_directory: Option<PathBuf>,
    legacy_directory: Option<PathBuf>,
    child: Option<CommandChild>,
    #[cfg(windows)]
    wrapper: Option<Arc<windows_process::Process>>,
    config: Option<RuntimeConfig>,
    generation: Option<String>,
    phase: Phase,
    restarted: bool,
}

#[derive(serde::Serialize)]
pub(crate) struct RuntimeStatus {
    #[serde(flatten)]
    config: Option<RuntimeConfig>,
    generation: Option<String>,
    status: Phase,
    recovered: bool,
}

#[derive(Clone, serde::Serialize)]
struct LifecycleUpdate {
    generation: Option<String>,
    status: Phase,
    recovered: bool,
}

impl Sidecar {
    pub(crate) fn new(external: Option<String>) -> Self {
        let config = external.map(|api_base| RuntimeConfig { api_base, process_key: String::new() });
        let phase = if config.is_some() { Phase::External } else { Phase::Starting };
        Self {
            directory: None, state_directory: None, legacy_directory: None, child: None,
            #[cfg(windows)]
            wrapper: None,
            config, generation: None, phase, restarted: false,
        }
    }

    pub(crate) fn initialize(&mut self, app: &AppHandle, directory: PathBuf, legacy: Option<PathBuf>) -> std::io::Result<()> {
        if self.phase == Phase::External {
            return Ok(());
        }
        let directory = std::path::absolute(directory)?;
        let name = directory.file_name().ok_or_else(|| std::io::Error::other("本地数据目录不可用"))?;
        let mut state_name = name.to_os_string();
        state_name.push(".sidecar");
        let state_directory = directory.with_file_name(state_name);
        fs::create_dir_all(&state_directory)?;
        self.directory = Some(directory);
        self.state_directory = Some(state_directory);
        self.legacy_directory = legacy;
        let result = self.start_for_previous(app, Phase::Starting);
        if let Err(error) = result {
            eprintln!("GeoSpectrum sidecar unavailable: {error}");
            self.phase = Phase::Blocked;
            self.publish(app);
        }
        Ok(())
    }

    fn start_for_previous(&mut self, app: &AppHandle, phase: Phase) -> Result<(), String> {
        let directory = self.directory.as_ref().ok_or("本地数据目录不可用")?;
        let state_directory = self.state_directory.as_ref().ok_or("本地服务监管目录不可用")?;
        if !worker_has_exited(state_directory) {
            return Err("上一轮本地服务仍在退出，请稍后再试".into());
        }
        let (reconcile, apply_location) = match Marker::read(state_directory) {
            Ok(previous) => startup_policy(phase, previous.as_ref().map(|marker| marker.state.as_str())),
            Err(_) => (true, false),
        };
        let port = reserve_loopback_port().map_err(|error| error.to_string())?;
        let generation = Uuid::new_v4().as_simple().to_string();
        let process_key = Uuid::new_v4().as_simple().to_string();
        Marker {
            generation: generation.clone(), state: "starting".into(),
            worker_pid: None, worker_birth: None,
        }.write(state_directory)?;
        let mut command = app.shell().sidecar("geospectrum-backend").map_err(|error| error.to_string())?
            .args(["--host", "127.0.0.1", "--port", &port.to_string()])
            .env("SPECTRUM_DATA_DIR", directory)
            .env("GEOSPECTRUM_SIDECAR_GENERATION", &generation)
            .env("GEOSPECTRUM_SIDECAR_STATE_DIR", state_directory)
            .env("GEOSPECTRUM_APPLY_DATA_LOCATION", if apply_location { "1" } else { "0" })
            .env("GEOSPECTRUM_SIDECAR_RECONCILE", if reconcile { "1" } else { "0" });
        if let Some(legacy) = self.legacy_directory.as_ref() {
            command = command.env("GEOSPECTRUM_LEGACY_DATA_DIR", legacy);
        }
        let (mut receiver, mut child) = command.spawn().map_err(|error| error.to_string())?;
        #[cfg(windows)]
        let wrapper = windows_process::Process::open(child.pid(), false).map(Arc::new);
        if let Err(error) = child.write(format!("{process_key}\n").as_bytes()) {
            let _ = child.kill();
            return Err(error.to_string());
        }
        self.child = Some(child);
        #[cfg(windows)]
        { self.wrapper = wrapper.clone(); }
        self.generation = Some(generation.clone());
        self.config = Some(RuntimeConfig { api_base: format!("http://127.0.0.1:{port}"), process_key });
        self.phase = phase;
        self.publish(app);
        #[cfg(windows)]
        if let Some(wrapper) = wrapper {
            // The plugin's terminal event waits for inherited output pipes.
            // Observe the wrapper handle too so a surviving worker cannot
            // conceal the wrapper's death by keeping those pipes open.
            let handle = app.clone();
            let generation = generation.clone();
            std::thread::spawn(move || handle_termination(&handle, &generation, wrapper.wait(u32::MAX)));
        }
        let handle = app.clone();
        tauri::async_runtime::spawn(async move {
            let mut terminated = false;
            while let Some(event) = receiver.recv().await {
                match event {
                    CommandEvent::Terminated(_) => {
                        terminated = true;
                        break;
                    }
                    CommandEvent::Stdout(line) if line.trim_ascii_end() == READY_LINE => handle_ready(&handle, &generation),
                    _ => {}
                }
            }
            handle_termination(&handle, &generation, terminated);
        });
        Ok(())
    }

    pub(crate) fn exit_config(&self) -> Option<RuntimeConfig> {
        self.config.clone().filter(|config| !config.process_key.is_empty())
    }

    pub(crate) fn stop(&mut self) {
        let mut child = self.child.take();
        if let Some(child) = child.as_mut() {
            // Send shutdown on the authenticated owner's pipe; dropping it
            // also signals EOF to the worker if the freezer parent is gone.
            let _ = child.write(b"\n");
        }
        #[cfg(windows)]
        if let Some(directory) = self.state_directory.as_ref().filter(|_| self.generation.is_some()) {
            let worker = self.confirmed_worker(directory);
            let until = Instant::now() + Duration::from_secs(2);
            while !worker_has_exited(directory) && Instant::now() < until {
                std::thread::sleep(Duration::from_millis(40));
            }
            if !worker_has_exited(directory) {
                if let Some(worker) = worker.or_else(|| self.confirmed_worker(directory)) {
                    worker.terminate();
                    let _ = worker.wait(2000);
                }
            }
            let wrapper = self.wrapper.take();
            if wrapper.as_ref().is_none_or(|process| !process.wait(1000)) {
                if let Some(child) = child.take() {
                    let _ = child.kill();
                }
                if let Some(process) = wrapper {
                    let _ = process.wait(1000);
                }
            }
        }
        self.generation = None;
        self.config = None;
    }

    #[cfg(windows)]
    fn confirmed_worker(&self, directory: &Path) -> Option<windows_process::Process> {
        let marker = Marker::read(directory).ok().flatten()?;
        if self.generation.as_deref() != Some(marker.generation.as_str()) {
            return None;
        }
        let worker = windows_process::Process::open(marker.worker_pid?, true)?;
        (worker.birth()? == marker.worker_birth?).then_some(worker)
    }

    fn status(&self) -> RuntimeStatus {
        RuntimeStatus { config: self.config.clone(), generation: self.generation.clone(),
                        status: self.phase, recovered: self.restarted }
    }

    fn publish(&self, app: &AppHandle) {
        let _ = app.emit(LIFECYCLE_EVENT, LifecycleUpdate {
            generation: self.generation.clone(), status: self.phase, recovered: self.restarted,
        });
    }
}

fn can_restart(marker: Option<&Marker>, generation: &str, terminated: bool, worker_exited: bool, restarted: bool) -> bool {
    terminated && worker_exited && !restarted && marker.is_some_and(|marker| {
        marker.generation == generation
    })
}

fn handle_ready(app: &AppHandle, generation: &str) {
    let state = app.state::<SidecarState>();
    let mut state = state.0.lock().unwrap();
    if state.generation.as_deref() == Some(generation) && matches!(state.phase, Phase::Starting | Phase::Recovering) {
        state.phase = Phase::Running;
        state.publish(app);
    }
}

fn handle_termination(app: &AppHandle, generation: &str, terminated: bool) {
    let exit = app.state::<Mutex<ExitState>>();
    let exit = exit.lock().unwrap();
    let state = app.state::<SidecarState>();
    let mut state = state.0.lock().unwrap();
    if state.generation.as_deref() != Some(generation) || state.child.is_none() {
        return;
    }
    let directory = state.state_directory.as_ref().expect("owned sidecar has a state directory");
    let worker_exited = worker_has_exited(directory);
    let marker = Marker::read(directory).ok().flatten();
    let restart = matches!(*exit, ExitState::Idle)
        && can_restart(marker.as_ref(), generation, terminated, worker_exited, state.restarted);
    state.child.take();
    #[cfg(windows)]
    { state.wrapper.take(); }
    state.config = None;
    state.phase = Phase::Blocked;
    if restart {
        state.restarted = true;
        match state.start_for_previous(app, Phase::Recovering) {
            Ok(()) => return,
            Err(error) => eprintln!("GeoSpectrum sidecar recovery failed: {error}"),
        }
    }
    state.publish(app);
}

#[tauri::command]
pub(crate) fn runtime_config(state: State<'_, SidecarState>) -> RuntimeStatus {
    state.0.lock().unwrap().status()
}

#[tauri::command]
pub(crate) async fn retry_backend_start(app: AppHandle) -> Result<(), String> {
    let handle = app.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let exit = handle.state::<Mutex<ExitState>>();
        let exit = exit.lock().unwrap();
        let state = handle.state::<SidecarState>();
        let mut state = state.0.lock().unwrap();
        if !matches!(*exit, ExitState::Idle) || state.phase != Phase::Blocked {
            return Err("本地服务状态已变化，请刷新后重试".into());
        }
        state.start_for_previous(&handle, Phase::Recovering)?;
        state.restarted = true;
        Ok(())
    }).await.map_err(|error| error.to_string())?
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_fresh_start_without_interrupted_capture_can_switch_data_directories() {
        assert_eq!(startup_policy(Phase::Starting, Some("closed")), (true, true));
        assert_eq!(startup_policy(Phase::Starting, Some("idle")), (false, true));
        assert_eq!(startup_policy(Phase::Starting, Some("busy")), (true, false));
        assert_eq!(startup_policy(Phase::Starting, Some("starting")), (true, false));
        assert_eq!(startup_policy(Phase::Recovering, Some("idle")), (false, false));
    }

    #[test]
    fn an_exited_worker_from_this_generation_may_restart_once_even_after_interrupted_capture() {
        let idle = Marker { generation: "current".into(), state: "idle".into(),
                            worker_pid: None, worker_birth: None };
        let active = Marker { state: "busy".into(), generation: idle.generation.clone(), ..idle };
        assert!(can_restart(Some(&idle), "current", true, true, false));
        assert!(!can_restart(Some(&idle), "other", true, true, false));
        assert!(!can_restart(Some(&idle), "current", true, false, false));
        assert!(!can_restart(Some(&idle), "current", false, true, false));
        assert!(!can_restart(Some(&idle), "current", true, true, true));
        assert!(can_restart(Some(&active), "current", true, true, false));
        assert!(!can_restart(None, "current", true, true, false));
    }
}
