// PyroDisplay desktop app: runs the server, lives in the system tray, shows the display in its own window
// and switches between computers. The display itself is the web page served by the PyroDisplay server.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs;
use std::io::{Read, Write};
use std::net::{TcpStream, ToSocketAddrs, UdpSocket};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use tauri::image::Image;
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::tray::TrayIconBuilder;
use tauri::webview::NewWindowResponse;
use tauri::{AppHandle, Manager, RunEvent, State, Url, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_autostart::{MacosLauncher, ManagerExt};

const DEFAULT_PORT: u16 = 8765;
const DISCOVERY_PORT: u16 = 8766;

#[derive(Serialize, Deserialize, Clone, Debug)]
struct Computer {
    name: String,
    url: String,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(default)]
struct Settings {
    computers: Vec<Computer>,
    current: usize,
    /// This computer runs the PyroDisplay server (the app starts and stops it).
    host: bool,
    open_on_start: bool,
    fullscreen: bool,
    port: u16,
    /// The first-run wizard has been completed (until then nothing starts, so the choice is made first).
    setup_done: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            computers: vec![Computer { name: "This PC".into(), url: format!("http://127.0.0.1:{}", DEFAULT_PORT) }],
            current: 0,
            host: true,
            open_on_start: false,
            fullscreen: false,
            port: DEFAULT_PORT,
            setup_done: false,
        }
    }
}

struct AppState {
    settings: Mutex<Settings>,
    settings_path: PathBuf,
    first_run: bool,
    /// The launcher process we started (None when the server was already running or we are a client only).
    server: Mutex<Option<Child>>,
}

// ---------------------------------------------------------------- settings

fn load_settings(path: &Path) -> (Settings, bool) {
    match fs::read_to_string(path) {
        Ok(text) => {
            let mut s: Settings = serde_json::from_str(&text).unwrap_or_default();
            if s.computers.is_empty() {
                s.computers = Settings::default().computers;
            }
            if s.current >= s.computers.len() {
                s.current = 0;
            }
            (s, false)
        }
        Err(_) => (Settings::default(), true),
    }
}

fn save_settings(state: &AppState) {
    let s = state.settings.lock().unwrap().clone();
    if let Some(dir) = state.settings_path.parent() {
        let _ = fs::create_dir_all(dir);
    }
    if let Ok(text) = serde_json::to_string_pretty(&s) {
        let _ = fs::write(&state.settings_path, text);
    }
}

fn current_url(s: &Settings) -> String {
    s.computers.get(s.current).map(|c| c.url.clone()).unwrap_or_else(|| format!("http://127.0.0.1:{}", DEFAULT_PORT))
}

/// Accepts "192.168.1.5", "192.168.1.5:8765" or a full http:// address.
fn normalize_url(raw: &str) -> Option<String> {
    let t = raw.trim().trim_end_matches('/');
    if t.is_empty() || t.len() > 200 || t.contains(char::is_whitespace) {
        return None;
    }
    let with_scheme = if t.starts_with("http://") || t.starts_with("https://") { t.to_string() } else { format!("http://{}", t) };
    let url = Url::parse(&with_scheme).ok()?;
    let host = url.host_str()?;
    let port = url.port().unwrap_or(if url.scheme() == "https" { 443 } else { DEFAULT_PORT });
    Some(format!("{}://{}:{}", url.scheme(), host, port))
}

// ---------------------------------------------------------------- paths and runtime

fn data_dir() -> PathBuf {
    if let Ok(p) = std::env::var("PYRODISPLAY_DATA_DIR") {
        return PathBuf::from(p);
    }
    if cfg!(windows) {
        let local = std::env::var("LOCALAPPDATA").unwrap_or_else(|_| ".".into());
        PathBuf::from(local).join("PyroDisplay")
    } else {
        let home = std::env::var("HOME").unwrap_or_else(|_| ".".into());
        PathBuf::from(home).join(".local").join("share").join("pyrodisplay")
    }
}

fn read_version(dir: &Path) -> (u32, u32, u32) {
    let text = fs::read_to_string(dir.join("VERSION")).unwrap_or_default();
    let mut it = text.trim().split('.').map(|p| p.parse::<u32>().unwrap_or(0));
    (it.next().unwrap_or(0), it.next().unwrap_or(0), it.next().unwrap_or(0))
}

fn copy_dir(from: &Path, to: &Path) -> std::io::Result<()> {
    fs::create_dir_all(to)?;
    for entry in fs::read_dir(from)? {
        let entry = entry?;
        let target = to.join(entry.file_name());
        if entry.file_type()?.is_dir() {
            copy_dir(&entry.path(), &target)?;
        } else {
            fs::copy(entry.path(), &target)?;
        }
    }
    Ok(())
}

/// Puts the bundled server into the data folder (first run, or when the app ships a newer build than the one
/// the server updated itself to) and returns (data folder, python to use).
fn ensure_runtime(app: &AppHandle) -> Result<(PathBuf, String), String> {
    let base = data_dir();
    fs::create_dir_all(&base).map_err(|e| format!("cannot create {}: {}", base.display(), e))?;
    let res = app.path().resource_dir().map_err(|e| e.to_string())?.join("resources");
    let bundled = res.join("server");
    let installed = base.join("app");
    if bundled.join("pyrodisplay.py").is_file() {
        let need = !installed.join("pyrodisplay.py").is_file() || read_version(&bundled) > read_version(&installed);
        if need {
            let _ = fs::remove_dir_all(&installed);
            let _ = fs::remove_dir_all(base.join("app.pending"));
            let _ = fs::remove_dir_all(base.join("app.prev"));
            let _ = fs::remove_file(base.join("app.pending"));
            copy_dir(&bundled, &installed).map_err(|e| format!("cannot install the server: {}", e))?;
        }
    } else if !installed.join("pyrodisplay.py").is_file() {
        return Err("the server files are missing from this install".into());
    }
    let sup_src = res.join("runtime").join("supervisor.py");
    if sup_src.is_file() {
        fs::copy(&sup_src, base.join("supervisor.py")).map_err(|e| e.to_string())?;
    }
    let embedded = res.join("python").join(if cfg!(windows) { "python.exe" } else { "python3" });
    let python = if embedded.is_file() {
        embedded.to_string_lossy().to_string()
    } else if cfg!(windows) {
        "python".to_string()
    } else {
        "python3".to_string()
    };
    Ok((base, python))
}

/// Linux: keep the server running from boot as a systemd user service, so it also runs in Steam Game Mode
/// (Bazzite / SteamOS), where the desktop-only "start at login" of this app never happens.
/// Needs the server already copied into the data folder (ensure_runtime does that).
fn sync_linux_service(app: &AppHandle, want: bool) {
    if !cfg!(target_os = "linux") {
        return;
    }
    let home = std::env::var("HOME").unwrap_or_default();
    if home.is_empty() {
        return;
    }
    let dir = PathBuf::from(&home).join(".config").join("systemd").join("user");
    let unit = dir.join("pyrodisplay.service");
    let systemctl = |args: &[&str]| {
        let mut c = Command::new("systemctl");
        c.arg("--user").args(args).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
        for var in ["LD_LIBRARY_PATH", "LD_PRELOAD", "PYTHONHOME", "PYTHONPATH"] {
            c.env_remove(var);
        }
        c.status().map(|s| s.success()).unwrap_or(false)
    };
    if !want {
        if unit.is_file() {
            systemctl(&["disable", "--now", "pyrodisplay.service"]);
            let _ = fs::remove_file(&unit);
            systemctl(&["daemon-reload"]);
            log_line("removed the pyrodisplay systemd user service");
        }
        return;
    }
    let Ok((base, _python)) = ensure_runtime(app) else { return };
    let text = format!(
        "[Unit]\nDescription=PyroDisplay server\nStartLimitIntervalSec=0\n\n[Service]\nExecStart=/usr/bin/env python3 {sup} --base {base} --python python3\nRestart=on-failure\nRestartSec=3\n\n[Install]\nWantedBy=default.target\n",
        sup = base.join("supervisor.py").display(),
        base = base.display()
    );
    if fs::read_to_string(&unit).map(|t| t == text).unwrap_or(false) {
        systemctl(&["enable", "pyrodisplay.service"]); // already in place; make sure it is enabled
        return;
    }
    if fs::create_dir_all(&dir).is_err() || fs::write(&unit, text).is_err() {
        log_line("could not write the systemd user service file");
        return;
    }
    systemctl(&["daemon-reload"]);
    let ok = systemctl(&["enable", "pyrodisplay.service"]);
    log_line(&format!("systemd user service installed (enabled: {})", ok));
}

fn spawn_server(app: &AppHandle) -> Result<Child, String> {
    let (base, python) = ensure_runtime(app)?;
    log_line(&format!("starting the server with {} in {}", python, base.display()));
    let mut cmd = Command::new(&python);
    cmd.arg(base.join("supervisor.py")).arg("--base").arg(&base).arg("--python").arg(&python).stdin(Stdio::null());
    // Anything Python writes before its own log starts (a crash, a missing module) goes to desktop.log.
    match fs::OpenOptions::new().create(true).append(true).open(base.join("desktop.log")) {
        Ok(f) => {
            let f2 = f.try_clone().ok();
            cmd.stdout(Stdio::from(f));
            match f2 { Some(f2) => cmd.stderr(Stdio::from(f2)), None => cmd.stderr(Stdio::null()) };
        }
        Err(_) => { cmd.stdout(Stdio::null()).stderr(Stdio::null()); }
    }
    // An AppImage sets library and Python paths for its own bundled files. The system python3 must not inherit
    // them or it can fail to start (wrong libssl/libz, wrong stdlib).
    for var in ["LD_LIBRARY_PATH", "LD_PRELOAD", "PYTHONHOME", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE"] {
        cmd.env_remove(var);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000); // no console window
    }
    cmd.spawn().map_err(|e| format!("cannot start Python ({}): {}", python, e))
}

/// Starts the server if this computer is the host and nothing answers on the port yet.
fn start_server_if_needed(app: &AppHandle) {
    let state = app.state::<AppState>();
    let (host, port, setup_done) = {
        let s = state.settings.lock().unwrap();
        (s.host, s.port, s.setup_done)
    };
    if !host || !setup_done || http_health_ok("127.0.0.1", port) {
        return;
    }
    let mut guard = state.server.lock().unwrap();
    if let Some(child) = guard.as_mut() {
        if matches!(child.try_wait(), Ok(None)) {
            return; // our launcher is still running (the server may be restarting)
        }
    }
    match spawn_server(app) {
        Ok(child) => *guard = Some(child),
        Err(e) => {
            eprintln!("pyrodisplay: {}", e);
            log_line(&format!("could not start the server: {}", e));
        }
    }
}

fn stop_server(app: &AppHandle) {
    let state = app.state::<AppState>();
    let port = state.settings.lock().unwrap().port;
    let mut guard = state.server.lock().unwrap();
    if let Some(mut child) = guard.take() {
        http_post_quit("127.0.0.1", port);
        for _ in 0..10 {
            if matches!(child.try_wait(), Ok(Some(_))) {
                return;
            }
            std::thread::sleep(Duration::from_millis(200));
        }
        let _ = child.kill();
    }
}

// ---------------------------------------------------------------- tiny HTTP and discovery (no extra crates)

fn connect(host: &str, port: u16) -> Option<TcpStream> {
    let addr = (host, port).to_socket_addrs().ok()?.next()?;
    let s = TcpStream::connect_timeout(&addr, Duration::from_millis(600)).ok()?;
    let _ = s.set_read_timeout(Some(Duration::from_millis(900)));
    let _ = s.set_write_timeout(Some(Duration::from_millis(900)));
    Some(s)
}

fn http_health_ok(host: &str, port: u16) -> bool {
    let Some(mut s) = connect(host, port) else { return false };
    if s.write_all(b"GET /health HTTP/1.0\r\nHost: localhost\r\n\r\n").is_err() {
        return false;
    }
    let mut buf = [0u8; 64];
    let n = s.read(&mut buf).unwrap_or(0);
    String::from_utf8_lossy(&buf[..n]).contains(" 200")
}

fn http_post_quit(host: &str, port: u16) {
    if let Some(mut s) = connect(host, port) {
        let _ = s.write_all(b"POST /api/quit HTTP/1.0\r\nHost: localhost\r\nContent-Length: 2\r\n\r\n{}");
        let mut sink = [0u8; 64];
        let _ = s.read(&mut sink);
    }
}

#[derive(Serialize, Clone)]
struct Found {
    name: String,
    url: String,
    version: String,
}

fn discover_blocking() -> Vec<Found> {
    let mut out: Vec<Found> = Vec::new();
    let Ok(sock) = UdpSocket::bind("0.0.0.0:0") else { return out };
    let _ = sock.set_broadcast(true);
    let _ = sock.set_read_timeout(Some(Duration::from_millis(250)));
    let _ = sock.send_to(b"PYRODISPLAY?", ("255.255.255.255", DISCOVERY_PORT));
    let end = std::time::Instant::now() + Duration::from_millis(1400);
    let mut buf = [0u8; 2048];
    while std::time::Instant::now() < end {
        let Ok((n, from)) = sock.recv_from(&mut buf) else { continue };
        let Ok(v) = serde_json::from_slice::<serde_json::Value>(&buf[..n]) else { continue };
        let Some(port) = v.get("port").and_then(|p| p.as_u64()) else { continue };
        let url = format!("http://{}:{}", from.ip(), port);
        if out.iter().any(|f| f.url == url) {
            continue;
        }
        out.push(Found {
            name: v.get("name").and_then(|x| x.as_str()).unwrap_or("PyroDisplay").chars().take(40).collect(),
            url,
            version: v.get("version").and_then(|x| x.as_str()).unwrap_or("").chars().take(20).collect(),
        });
    }
    out
}

// ---------------------------------------------------------------- windows

fn show_window(app: &AppHandle, label: &str) -> bool {
    if let Some(w) = app.get_webview_window(label) {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
        true
    } else {
        false
    }
}

/// Appends a line to desktop.log in the data folder (the launcher's own errors, which would otherwise be invisible).
fn log_line(msg: &str) {
    use std::io::Write as _;
    let dir = data_dir();
    let _ = fs::create_dir_all(&dir);
    if let Ok(mut f) = fs::OpenOptions::new().create(true).append(true).open(dir.join("desktop.log")) {
        let _ = writeln!(f, "{}", msg);
    }
}

fn is_local(url: &str) -> bool {
    url.contains("//127.0.0.1") || url.contains("//localhost")
}

/// Open a web link in the person's own browser (the app windows ignore target=_blank links by themselves).
fn open_external(url: &str) {
    if !(url.starts_with("https://") || url.starts_with("http://")) {
        return;
    }
    #[cfg(target_os = "windows")]
    let mut cmd = {
        use std::os::windows::process::CommandExt;
        let mut c = Command::new("rundll32");
        c.arg("url.dll,FileProtocolHandler").arg(url);
        c.creation_flags(0x08000000);
        c
    };
    #[cfg(target_os = "macos")]
    let mut cmd = {
        let mut c = Command::new("open");
        c.arg(url);
        c
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut cmd = {
        let mut c = Command::new("xdg-open");
        c.arg(url);
        // the AppImage's own libraries must not leak into the browser
        for k in ["LD_LIBRARY_PATH", "LD_PRELOAD", "PYTHONHOME", "PYTHONPATH"] {
            c.env_remove(k);
        }
        c
    };
    let _ = cmd.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn();
}

/// Links to other sites open in the browser; links to this computer's own pages (previews) open normally.
fn on_new_window_handler(url: Url) -> NewWindowResponse<tauri::Wry> {
    if is_local(url.as_str()) {
        NewWindowResponse::Allow
    } else {
        open_external(url.as_str());
        NewWindowResponse::Deny
    }
}

/// A window for a page on this computer. While the local server is still starting (or not running) it shows a
/// "starting" page that keeps checking and then loads the real page, instead of a browser error.
fn build_page(app: &AppHandle, label: &str, title: &str, url: &str, size: (f64, f64), fullscreen: bool) {
    let Ok(parsed) = url.parse::<Url>() else { return };
    let port = app.state::<AppState>().settings.lock().unwrap().port;
    let local_down = is_local(url) && !http_health_ok("127.0.0.1", port);
    let b = if local_down {
        let target = serde_json::to_string(url).unwrap_or_else(|_| "\"\"".into());
        WebviewWindowBuilder::new(app, label, WebviewUrl::App("waiting.html".into()))
            .initialization_script(&format!("window.__PD_TARGET={};", target))
    } else {
        WebviewWindowBuilder::new(app, label, WebviewUrl::External(parsed))
    };
    let _ = b
        .on_new_window(|url, _features| on_new_window_handler(url))
        .title(title)
        .inner_size(size.0, size.1)
        .fullscreen(fullscreen)
        .build();
}

fn open_display(app: &AppHandle) {
    if show_window(app, "display") {
        return;
    }
    let state = app.state::<AppState>();
    let (url, fullscreen) = {
        let s = state.settings.lock().unwrap();
        (current_url(&s), s.fullscreen)
    };
    build_page(app, "display", "PyroDisplay", &url, (480.0, 960.0), fullscreen);
}

fn open_settings(app: &AppHandle) {
    if show_window(app, "settings") {
        return;
    }
    let url = format!("{}/settings", current_url(&app.state::<AppState>().settings.lock().unwrap()));
    build_page(app, "settings", "PyroDisplay settings", &url, (1000.0, 800.0), false);
}

fn open_manage(app: &AppHandle) {
    if show_window(app, "manage") {
        return;
    }
    let _ = WebviewWindowBuilder::new(app, "manage", WebviewUrl::App("index.html".into()))
        .on_new_window(|url, _features| on_new_window_handler(url))
        .title("PyroDisplay computers")
        .inner_size(600.0, 780.0)
        .build();
}

fn toggle_fullscreen(app: &AppHandle) {
    let state = app.state::<AppState>();
    let now = {
        let mut s = state.settings.lock().unwrap();
        s.fullscreen = !s.fullscreen;
        s.fullscreen
    };
    save_settings(&state);
    if let Some(w) = app.get_webview_window("display") {
        let _ = w.set_fullscreen(now);
    } else {
        open_display(app);
    }
}

/// Points the display and settings windows at the chosen computer.
fn navigate_windows(app: &AppHandle) {
    let url = current_url(&app.state::<AppState>().settings.lock().unwrap());
    for (label, suffix) in [("display", ""), ("settings", "/settings")] {
        if let Some(w) = app.get_webview_window(label) {
            let target = serde_json::to_string(&format!("{}{}", url, suffix)).unwrap_or_default();
            let _ = w.eval(&format!("window.location.replace({})", target));
        }
    }
}

// ---------------------------------------------------------------- tray

fn build_menu(app: &AppHandle) -> tauri::Result<Menu<tauri::Wry>> {
    let state = app.state::<AppState>();
    let s = state.settings.lock().unwrap().clone();
    let menu = Menu::new(app)?;
    menu.append(&MenuItem::with_id(app, "open", "Open display", true, None::<&str>)?)?;
    menu.append(&MenuItem::with_id(app, "settings", "Open settings", true, None::<&str>)?)?;
    menu.append(&MenuItem::with_id(app, "manage", "Setup and computers...", true, None::<&str>)?)?;
    menu.append(&CheckMenuItem::with_id(app, "fullscreen", "Full screen", true, s.fullscreen, None::<&str>)?)?;
    menu.append(&PredefinedMenuItem::separator(app)?)?;
    let sub = Submenu::with_id(app, "pcs", "Switch computer", true)?;
    for (i, c) in s.computers.iter().enumerate() {
        sub.append(&CheckMenuItem::with_id(app, format!("pc:{}", i), &c.name, true, i == s.current, None::<&str>)?)?;
    }
    sub.append(&PredefinedMenuItem::separator(app)?)?;
    sub.append(&MenuItem::with_id(app, "manage", "Find or edit computers...", true, None::<&str>)?)?;
    menu.append(&sub)?;
    let auto = app.autolaunch().is_enabled().unwrap_or(false);
    menu.append(&CheckMenuItem::with_id(app, "autostart", "Start at login", true, auto, None::<&str>)?)?;
    menu.append(&PredefinedMenuItem::separator(app)?)?;
    menu.append(&MenuItem::with_id(app, "quit", "Quit PyroDisplay", true, None::<&str>)?)?;
    Ok(menu)
}

fn refresh_menu(app: &AppHandle) {
    if let (Some(tray), Ok(menu)) = (app.tray_by_id("main"), build_menu(app)) {
        let _ = tray.set_menu(Some(menu));
    }
}

fn switch_to(app: &AppHandle, idx: usize) {
    let state = app.state::<AppState>();
    {
        let mut s = state.settings.lock().unwrap();
        if idx >= s.computers.len() {
            return;
        }
        s.current = idx;
    }
    save_settings(&state);
    refresh_menu(app);
    navigate_windows(app);
}

fn on_menu(app: &AppHandle, id: &str) {
    match id {
        "open" => open_display(app),
        "settings" => open_settings(app),
        "fullscreen" => {
            toggle_fullscreen(app);
            refresh_menu(app);
        }
        "manage" => open_manage(app),
        "autostart" => {
            let al = app.autolaunch();
            if al.is_enabled().unwrap_or(false) {
                let _ = al.disable();
            } else {
                let _ = al.enable();
            }
            refresh_menu(app);
        }
        "quit" => {
            stop_server(app);
            app.exit(0);
        }
        other => {
            if let Some(n) = other.strip_prefix("pc:").and_then(|n| n.parse::<usize>().ok()) {
                switch_to(app, n);
            }
        }
    }
}

// ---------------------------------------------------------------- commands for the manager window

#[derive(Serialize)]
struct StateView {
    settings: Settings,
    autostart: bool,
    server_running: bool,
}

#[tauri::command]
fn get_state(app: AppHandle, state: State<AppState>) -> StateView {
    let settings = state.settings.lock().unwrap().clone();
    let running = http_health_ok("127.0.0.1", settings.port);
    StateView { settings, autostart: app.autolaunch().is_enabled().unwrap_or(false), server_running: running }
}

#[tauri::command]
fn save_all(app: AppHandle, state: State<AppState>, computers: Vec<Computer>, current: usize, host: bool, open_on_start: bool, autostart: bool) -> Result<(), String> {
    let mut cleaned = Vec::new();
    for c in computers.iter().take(20) {
        let name: String = c.name.trim().chars().take(40).collect();
        let url = normalize_url(&c.url).ok_or_else(|| format!("\"{}\" is not a valid address", c.url))?;
        cleaned.push(Computer { name: if name.is_empty() { url.clone() } else { name }, url });
    }
    if cleaned.is_empty() {
        return Err("add at least one computer".into());
    }
    {
        let mut s = state.settings.lock().unwrap();
        s.current = if current < cleaned.len() { current } else { 0 };
        s.computers = cleaned;
        s.host = host;
        s.open_on_start = open_on_start;
        s.setup_done = true;
    }
    save_settings(&state);
    let al = app.autolaunch();
    let _ = if autostart { al.enable() } else { al.disable() };
    refresh_menu(&app);
    navigate_windows(&app);
    let handle = app.clone();
    std::thread::spawn(move || {
        sync_linux_service(&handle, host && autostart);
        start_server_if_needed(&handle);
    });
    Ok(())
}

#[tauri::command]
async fn discover() -> Vec<Found> {
    tauri::async_runtime::spawn_blocking(discover_blocking).await.unwrap_or_default()
}

#[tauri::command]
async fn open_display_cmd(app: AppHandle) {
    open_display(&app);
}

// ---------------------------------------------------------------- main

fn main() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if !show_window(app, "display") && !show_window(app, "manage") {
                open_manage(app);
            }
        }))
        .plugin(tauri_plugin_autostart::init(MacosLauncher::LaunchAgent, None))
        .invoke_handler(tauri::generate_handler![get_state, save_all, discover, open_display_cmd])
        .setup(|app| {
            let dir = app.path().app_config_dir().unwrap_or_else(|_| PathBuf::from("."));
            let path = dir.join("desktop.json");
            let (settings, first_run) = load_settings(&path);
            app.manage(AppState { settings: Mutex::new(settings), settings_path: path, first_run, server: Mutex::new(None) });
            let handle = app.handle().clone();
            let icon = Image::from_bytes(include_bytes!("../icons/32x32.png"))?;
            TrayIconBuilder::with_id("main")
                .icon(icon)
                .tooltip("PyroDisplay")
                .menu(&build_menu(&handle)?)
                .on_menu_event(|app, event| on_menu(app, event.id().as_ref()))
                .build(app)?;
            // start the server in the background (the first run copies files), keep it alive, then open windows
            let h = handle.clone();
            std::thread::spawn(move || {
                start_server_if_needed(&h);
                let (first, setup_done, open) = {
                    let st = h.state::<AppState>();
                    let s = st.settings.lock().unwrap();
                    (st.first_run, s.setup_done, s.open_on_start)
                };
                if first {
                    save_settings(&h.state::<AppState>());
                }
                if !setup_done {
                    // first run: the wizard asks what this device is for before anything starts
                    let h2 = h.clone();
                    let _ = h.run_on_main_thread(move || open_manage(&h2));
                } else if open {
                    let h2 = h.clone();
                    let _ = h.run_on_main_thread(move || open_display(&h2));
                }
                loop {
                    std::thread::sleep(Duration::from_secs(15));
                    start_server_if_needed(&h);
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building the PyroDisplay app");
    app.run(|app_handle, event| {
        if let RunEvent::ExitRequested { api, code, .. } = event {
            if code.is_none() {
                api.prevent_exit(); // closing the last window leaves the tray icon running
            } else {
                stop_server(app_handle);
            }
        }
    });
}
