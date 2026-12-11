// L.E.O. HUD Shell (Stage 1) — native Windows configuration + Tauri entry point
//
// Copied from the verified leo-tauri-poc. The pill appearance code below is the
// proven implementation, preserved unchanged:
//   1. SetWindowRgn  -> physically carves the window into a stadium (capsule).
//   2. DwmSetWindowAttribute (DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_DONOTROUND)
//      -> stops Windows 11 from re-rounding the corners (source of "gray corners").
//   3. DwmSetWindowAttribute (DWMWA_NCRENDERING = 0) -> no non-client system shadow.
//   4. DPI-aware positioning -> top-centre using real monitor size + per-window DPI.
//   5. Re-assert HWND_TOPMOST after repositioning (always-on-top).
//   6. ITaskbarList::DeleteTab after show -> no taskbar button.
//
// Stage 1 additions (backend bridge):
//   A. On startup, if nothing is listening on the backend port, spawn the existing
//      Python backend (`pythonw leo_backend.py`) as a child process and assign it
//      to a kill-on-close Job Object (no orphans even if this shell crashes).
//   B. Poll the backend port until Flask is listening (retries), then navigate the
//      webview from the embedded splash page to the Flask HUD (http://127.0.0.1:5000/hud).
//   C. On shell exit, terminate the child process we spawned (only ours; an
//      externally-started backend is left running).
//
// Environment overrides:
//   LEO_TAURI_BACKEND_URL  (default http://127.0.0.1:5000/hud)
//   LEO_TAURI_NO_SPAWN=1   (attach-only: never spawn the Python backend)
//   LEO_TAURI_PYTHON       (default C:\Users\HP\anaconda3\pythonw.exe)
//   LEO_TAURI_APP_DIR      (default C:\Users\HP\Desktop\Yaksh\LEO)

use std::net::TcpStream;
use std::process::Child;
use std::sync::Mutex;
use std::time::Duration;

use tauri::{AppHandle, Manager, WebviewUrl, WebviewWindowBuilder};

/// Pill geometry in *logical* (CSS) pixels — matches tauri.conf.json window size.
const PILL_W: i32 = 220;
const PILL_H: i32 = 38;
const TOP_MARGIN: i32 = 12;

// ---- Backend bridge configuration ----
const DEFAULT_BACKEND_URL: &str = "http://127.0.0.1:5000/hud";
const DEFAULT_PYTHON: &str = r"C:\Users\HP\anaconda3\pythonw.exe";
const DEFAULT_APP_DIR: &str = r"C:\Users\HP\Desktop\Yaksh\LEO";
const BACKEND_SCRIPT: &str = "leo_backend.py";
const CONNECT_TIMEOUT: Duration = Duration::from_millis(200);
const RETRY_INTERVAL: Duration = Duration::from_millis(500);

static BACKEND_CHILD: Mutex<Option<Child>> = Mutex::new(None);
static BACKEND_JOB_HANDLE: Mutex<Option<isize>> = Mutex::new(None);

fn backend_url() -> String {
    std::env::var("LEO_TAURI_BACKEND_URL").unwrap_or_else(|_| DEFAULT_BACKEND_URL.to_string())
}

fn python_path() -> String {
    std::env::var("LEO_TAURI_PYTHON").unwrap_or_else(|_| DEFAULT_PYTHON.to_string())
}

fn app_dir() -> String {
    std::env::var("LEO_TAURI_APP_DIR").unwrap_or_else(|_| DEFAULT_APP_DIR.to_string())
}

// ---- Win32 constants ----
const SM_CXSCREEN: i32 = 0; // primary-monitor width (physical px when DPI-aware)
const HWND_TOPMOST: isize = -1;
const SWP_NOSIZE: u32 = 0x0001;
const SWP_NOACTIVATE: u32 = 0x0010;
const SWP_SHOWWINDOW: u32 = 0x0040;

// DWM attributes
const DWMWA_WINDOW_CORNER_PREFERENCE: u32 = 33;
const DWMWCP_DONOTROUND: u32 = 1;
const DWMWA_NCRENDERING: u32 = 2; // 0 = non-client rendering off (no system shadow)

// ---- COM for ITaskbarList (removes the taskbar button) ----
const CLSCTX_INPROC_SERVER: u32 = 0x1;
// {56FDF344-FD6D-11d0-958A-006097C9A090}
const CLSID_TaskbarList: [u8; 16] = [
    0x44, 0xF3, 0xFD, 0x56, 0x6D, 0xFD, 0xD0, 0x11, 0x95, 0x8A, 0x00, 0x60, 0x97, 0xC9, 0xA0, 0x90,
];
// {56FDF342-FD6D-11d0-958A-006097C9A090}
const IID_ITaskbarList: [u8; 16] = [
    0x42, 0xF3, 0xFD, 0x56, 0x6D, 0xFD, 0xD0, 0x11, 0x95, 0x8A, 0x00, 0x60, 0x97, 0xC9, 0xA0, 0x90,
];

// Minimal GUID (same layout on win32: u32 a; u16 b; u16 c; u8[8] d)
#[repr(C)]
#[derive(Clone, Copy)]
struct Guid {
    data1: u32,
    data2: u16,
    data3: u16,
    data4: [u8; 8],
}

// IUnknown vtable — first 3 entries are always QueryInterface/AddRef/Release.
// ITaskbarList adds HrInit, AddTab, DeleteTab, ActivateTab, SetActiveAlt after them.
// We only need DeleteTab (vtable slot 6).
#[repr(C)]
struct ITaskbarListVtbl {
    query_interface: *const core::ffi::c_void,
    add_ref: *const core::ffi::c_void,
    release: *const core::ffi::c_void,
    hr_init: *const core::ffi::c_void,
    add_tab: *const core::ffi::c_void,
    delete_tab: *const core::ffi::c_void,
}

extern "system" {
    fn CoInitializeEx(reserved: *mut core::ffi::c_void, coinit: u32) -> i32;
    fn CoCreateInstance(
        rclsid: *const Guid,
        pouter: *mut core::ffi::c_void,
        dwclscontext: u32,
        riid: *const Guid,
        ppv: *mut *mut core::ffi::c_void,
    ) -> i32;
}

/// Append a line to a temp log file (works in release builds where stderr may
/// be unavailable for a GUI-subsystem exe). Used for shell diagnostics.
fn log_line(msg: &str) {
    use std::io::Write;
    let path = std::env::temp_dir().join("leo_hud_diag.log");
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(f, "{}", msg);
    }
}

// ============================================================================
// STAGE 1: BACKEND BRIDGE (detect, spawn, wait, navigate, shutdown)
// ============================================================================

/// True if something is listening on the backend host:port (TCP-level check).
fn backend_port_open(url: &tauri::Url) -> bool {
    let host = url.host_str().unwrap_or("127.0.0.1");
    let port = url.port_or_known_default().unwrap_or(80);
    let target = format!("{}:{}", host, port);
    match std::net::ToSocketAddrs::to_socket_addrs(&target) {
        Ok(mut addrs) => match addrs.next() {
            Some(addr) => TcpStream::connect_timeout(&addr, CONNECT_TIMEOUT).is_ok(),
            None => false,
        },
        Err(_) => false,
    }
}

/// Spawn the existing Python backend as a child process and assign it to a
/// kill-on-close Job Object. If the backend is already running (port open) or
/// spawning is disabled, this does nothing (attach mode).
fn ensure_backend_child(url: &tauri::Url) {
    if backend_port_open(url) {
        log_line("backend already listening -> attach mode, no spawn");
        return;
    }
    if std::env::var("LEO_TAURI_NO_SPAWN").map(|v| v == "1").unwrap_or(false) {
        log_line("LEO_TAURI_NO_SPAWN=1 -> spawn disabled");
        return;
    }

    match std::process::Command::new(python_path())
        .arg(BACKEND_SCRIPT)
        .current_dir(app_dir())
        // Stage 2A: tells main.py it was launched by the Tauri shell, so it
        // starts services but skips creating its own pywebview window.
        .env("LEO_TAURI_SHELL", "1")
        .spawn()
    {
        Ok(child) => {
            log_line(&format!(
                "spawned backend child pid={} ({} {} in {})",
                child.id(),
                python_path(),
                BACKEND_SCRIPT,
                app_dir()
            ));
            assign_child_to_kill_on_close_job(&child);
            *BACKEND_CHILD.lock().unwrap() = Some(child);
        }
        Err(e) => {
            log_line(&format!("failed to spawn backend child: {e}"));
        }
    }
}

#[repr(C)]
struct IoCounters {
    read_operation_count: u64,
    write_operation_count: u64,
    other_operation_count: u64,
    read_transfer_count: u64,
    write_transfer_count: u64,
    other_transfer_count: u64,
}

#[repr(C)]
struct JobObjectBasicLimitInformation {
    per_process_user_time_limit: i64,
    per_job_user_time_limit: i64,
    limit_flags: u32,
    minimum_working_set_size: usize,
    maximum_working_set_size: usize,
    active_process_limit: u32,
    affinity: usize,
    priority_class: u32,
    ui_limit: u32,
}

#[repr(C)]
struct JobObjectExtendedLimitInformation {
    basic_limit_information: JobObjectBasicLimitInformation,
    io_counters: IoCounters,
    process_memory_limit: usize,
    job_memory_limit: usize,
    peak_process_memory_used: usize,
    peak_job_memory_used: usize,
}

const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;
const JobObjectExtendedLimitInformationClass: u32 = 9;

extern "system" {
    fn CreateJobObjectW(attrs: *const core::ffi::c_void, name: *const u16) -> isize;
    fn SetInformationJobObject(
        job: isize,
        class: u32,
        info: *const JobObjectExtendedLimitInformation,
        size: u32,
    ) -> i32;
    fn AssignProcessToJobObject(job: isize, process: isize) -> i32;
    fn CloseHandle(handle: isize) -> i32;
}

/// Put the child in a Job Object flagged KILL_ON_JOB_CLOSE so the Python
/// backend cannot outlive this shell even if the shell crashes.
fn assign_child_to_kill_on_close_job(child: &Child) {
    let job = unsafe { CreateJobObjectW(core::ptr::null(), core::ptr::null()) };
    if job == 0 {
        log_line("CreateJobObjectW failed");
        return;
    }
    let mut limits = JobObjectExtendedLimitInformation {
        basic_limit_information: JobObjectBasicLimitInformation {
            per_process_user_time_limit: 0,
            per_job_user_time_limit: 0,
            limit_flags: JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
            minimum_working_set_size: 0,
            maximum_working_set_size: 0,
            active_process_limit: 0,
            affinity: 0,
            priority_class: 0,
            ui_limit: 0,
        },
        io_counters: IoCounters {
            read_operation_count: 0,
            write_operation_count: 0,
            other_operation_count: 0,
            read_transfer_count: 0,
            write_transfer_count: 0,
            other_transfer_count: 0,
        },
        process_memory_limit: 0,
        job_memory_limit: 0,
        peak_process_memory_used: 0,
        peak_job_memory_used: 0,
    };
    let ok = unsafe {
        SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformationClass,
            &mut limits,
            core::mem::size_of::<JobObjectExtendedLimitInformation>() as u32,
        )
    };
    if ok == 0 {
        log_line("SetInformationJobObject failed");
        unsafe { CloseHandle(job) };
        return;
    }
    use std::os::windows::io::AsRawHandle;
    let assigned = unsafe { AssignProcessToJobObject(job, child.as_raw_handle() as isize) };
    log_line(&format!(
        "job object: assigned={} (kill-on-close active)",
        assigned != 0
    ));
    *BACKEND_JOB_HANDLE.lock().unwrap() = Some(job);
}

/// Kill the backend child we spawned (no-op in attach mode).
fn shutdown_backend_child() {
    if let Some(mut child) = BACKEND_CHILD.lock().unwrap().take() {
        let pid = child.id();
        match child.kill() {
            Ok(_) => log_line(&format!("backend child pid={pid} terminated on shell exit")),
            Err(e) => log_line(&format!("backend child pid={pid} kill failed: {e}")),
        }
    }
    if let Some(job) = BACKEND_JOB_HANDLE.lock().unwrap().take() {
        let _ = unsafe { CloseHandle(job) }; // kill-on-close: any survivors die here
    }
}

/// Wait (with retries) until the backend port is listening, then navigate the
/// webview from the embedded splash page to the Flask HUD.
fn wait_for_backend_then_navigate(window: tauri::WebviewWindow, url: tauri::Url) {
    std::thread::spawn(move || {
        let mut attempt: u64 = 0;
        loop {
            if backend_port_open(&url) {
                log_line(&format!(
                    "backend ready after {attempt} poll(s) -> navigating webview to {url}"
                ));
                let js = format!("location.replace('{}');", url);
                match window.eval(&js) {
                    Ok(_) => log_line("navigation to backend HUD issued"),
                    Err(e) => log_line(&format!("webview navigation failed: {e}")),
                }
                return;
            }
            attempt += 1;
            if attempt == 1 || attempt % 20 == 0 {
                log_line(&format!(
                    "backend not ready yet (attempt {attempt}, port {}:{}) ...",
                    url.host_str().unwrap_or("127.0.0.1"),
                    url.port_or_known_default().unwrap_or(80)
                ));
            }
            std::thread::sleep(RETRY_INTERVAL);
        }
    });
}

// ============================================================================
// NATIVE PILL CONFIGURATION (unchanged from the verified PoC)
// ============================================================================

/// Remove the window from the taskbar after it has become visible.
///
/// Tao (Tauri's windowing layer) calls `ITaskbarList::DeleteTab` during window
/// *creation*, but the window is still hidden at that point. Windows re-adds a
/// taskbar button when the window is later shown (our `SetWindowPos` with
/// `SWP_SHOWWINDOW`), so `skipTaskbar: true` has no effect. Calling `DeleteTab`
/// again *after* the window is visible reliably hides the button.
fn remove_from_taskbar(hwnd: isize) {
    if hwnd == 0 {
        return;
    }
    unsafe {
        // COINIT_APARTMENTTHREADED = 0x2; S_OK(0) / S_FALSE(1) are both fine,
        // RPC_E_CHANGED_MODE (-2147417850) means it's already initialized differently — ignore.
        CoInitializeEx(core::ptr::null_mut(), 0x2);

        let clsid = Guid {
            data1: u32::from_le_bytes(CLSID_TaskbarList[0..4].try_into().unwrap()),
            data2: u16::from_le_bytes(CLSID_TaskbarList[4..6].try_into().unwrap()),
            data3: u16::from_le_bytes(CLSID_TaskbarList[6..8].try_into().unwrap()),
            data4: CLSID_TaskbarList[8..16].try_into().unwrap(),
        };
        let iid = Guid {
            data1: u32::from_le_bytes(IID_ITaskbarList[0..4].try_into().unwrap()),
            data2: u16::from_le_bytes(IID_ITaskbarList[4..6].try_into().unwrap()),
            data3: u16::from_le_bytes(IID_ITaskbarList[6..8].try_into().unwrap()),
            data4: IID_ITaskbarList[8..16].try_into().unwrap(),
        };

        let mut ptaskbar: *mut core::ffi::c_void = core::ptr::null_mut();
        let hr = CoCreateInstance(
            &clsid,
            core::ptr::null_mut(),
            CLSCTX_INPROC_SERVER,
            &iid,
            &mut ptaskbar,
        );
        log_line(&format!(
            "CoCreateInstance hr=0x{:08X} ptaskbar={:p}",
            hr as u32, ptaskbar
        ));
        if hr < 0 || ptaskbar.is_null() {
            return;
        }

        let vtbl = *(ptaskbar as *mut *const ITaskbarListVtbl);
        if !vtbl.is_null() {
            // ITaskbarList::HrInit() — REQUIRED before AddTab/DeleteTab take
            // effect. Without it those calls return S_OK but do nothing.
            type HrInitFn = extern "system" fn(this: *mut core::ffi::c_void) -> i32;
            let hr_init: HrInitFn = core::mem::transmute((*vtbl).hr_init);
            let ihr = hr_init(ptaskbar);
            log_line(&format!("HrInit hr={} (0x{:08X})", ihr, ihr as u32));

            // ITaskbarList::DeleteTab(HWND)
            type DeleteTabFn = extern "system" fn(this: *mut core::ffi::c_void, hwnd: isize) -> i32;
            let delete_tab: DeleteTabFn = core::mem::transmute((*vtbl).delete_tab);
            let dhr = delete_tab(ptaskbar, hwnd);
            log_line(&format!(
                "DeleteTab hr={} (0x{:08X}) hwnd=0x{:X}",
                dhr,
                dhr as u32,
                hwnd
            ));
            // ITaskbarList::Release() — vtable slot 2
            type ReleaseFn = extern "system" fn(this: *mut core::ffi::c_void) -> u32;
            let release: ReleaseFn = core::mem::transmute((*vtbl).release);
            release(ptaskbar);
        } else {
            log_line("vtbl is NULL");
        }
    }
}

extern "system" {
    fn GetDpiForWindow(hwnd: isize) -> u32;
    fn GetSystemMetrics(index: i32) -> i32;
    fn GetWindowRect(hwnd: isize, rect: *mut RECT) -> i32;
    fn GetClientRect(hwnd: isize, rect: *mut RECT) -> i32;
    fn ClientToScreen(hwnd: isize, pt: *mut POINT) -> i32;
    fn SetWindowPos(
        hwnd: isize,
        insert_after: isize,
        x: i32,
        y: i32,
        cx: i32,
        cy: i32,
        flags: u32,
    ) -> i32;
    fn CreateRoundRectRgn(
        x1: i32, y1: i32, x2: i32, y2: i32, width: i32, height: i32,
    ) -> isize;
    fn SetWindowRgn(hwnd: isize, hrgn: isize, redraw: i32) -> i32;
    fn DwmSetWindowAttribute(
        hwnd: isize,
        attr: u32,
        data: *mut core::ffi::c_void,
        size: u32,
    ) -> i32;
}

fn config_window(hwnd: isize) {
    if hwnd == 0 {
        return;
    }

    // --- DPI: logical -> physical scale for this window's monitor ---
    let dpi = unsafe { GetDpiForWindow(hwnd) };
    let dpi = if dpi == 0 { 96 } else { dpi };
    let scale = dpi as f64 / 96.0;

    let phys_w = (PILL_W as f64 * scale).round() as i32;
    let phys_h = (PILL_H as f64 * scale).round() as i32;

    // 1 & 2. Suppress Windows 11 default DWM corner rounding and non-client
    //    shadow; otherwise DWM re-rounds the carved region (gray corners).
    unsafe {
        let no_round = DWMWCP_DONOTROUND;
        DwmSetWindowAttribute(
            hwnd,
            DWMWA_WINDOW_CORNER_PREFERENCE,
            &no_round as *const u32 as *mut core::ffi::c_void,
            4,
        );
        let nc_off = 0u32;
        DwmSetWindowAttribute(
            hwnd,
            DWMWA_NCRENDERING,
            &nc_off as *const u32 as *mut core::ffi::c_void,
            4,
        );
    }

    // 3. Carve the native window into a perfect stadium (capsule), anchored on
    //    the CLIENT rect (the webview area). See set_client_anchored_region:
    //    outer-rect anchoring covered invisible non-client borders with a white
    //    halo. Corner ellipse height == phys_h -> semicircular stadium ends.
    unsafe {
        set_client_anchored_region(hwnd, phys_h);
    }

    // 4. Top-centre positioning using the real (physical) primary-monitor size.
    let screen_w = unsafe { GetSystemMetrics(SM_CXSCREEN) };
    // Centre the CLIENT (webview) area, not the outer rect: tao's invisible
    // non-client borders offset the client by ~(11,2) physical, so the raw
    // formula would land the visible pill ~11px right of true centre.
    let (off_x, off_y) = client_offset(hwnd);
    let x = ((screen_w - phys_w) / 2).max(0) - off_x;
    let y = (TOP_MARGIN as f64 * scale).round() as i32 - off_y;

    // 5. Reposition + re-assert always-on-top.
    unsafe {
        SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            x,
            y,
            0,
            0,
            SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
        );
    }

    // 6. The window is now visible; remove it from the taskbar (see note on
    //    remove_from_taskbar). This must happen *after* SWP_SHOWWINDOW.
    remove_from_taskbar(hwnd);

    log_line(&format!(
        "dpi={} phys={}x{} top-centre @ ({},{})",
        dpi, phys_w, phys_h, x, y
    ));
}

// ============================================================================
// STAGE 2C: GEOMETRY AUTHORITY (expand/collapse) + /hud_events CONSUMER
// ============================================================================

/// Expanded HUD geometry in logical pixels (mirrors LEO config.py defaults).
const EXPANDED_W: f64 = 580.0;
const EXPANDED_H: f64 = 440.0;
const EXPANDED_CORNER_DIAMETER: f64 = 32.0; // 16px radius rounded rect (matches config intent)

/// Native shape + topmost re-assert for the current window size.
/// Collapsed: stadium (corner ellipse = height). Expanded: 16px-radius rounded rect.
/// The window rect is queried live, so this works for any size/DPI.
fn apply_native_shape(hwnd: isize, expanded: bool) {
    if hwnd == 0 {
        return;
    }
    unsafe {
        let mut rect = RECT { left: 0, top: 0, right: 0, bottom: 0 };
        if GetWindowRect(hwnd, &mut rect) == 0 {
            return;
        }
        let w = rect.right - rect.left;
        let h = rect.bottom - rect.top;
        if w <= 0 || h <= 0 {
            return;
        }
        let dpi = GetDpiForWindow(hwnd);
        let dpi = if dpi == 0 { 96 } else { dpi };
        let scale = dpi as f64 / 96.0;

        // DWM: no corner rounding, no accent border (same as PoC/config path).
        let no_round = DWMWCP_DONOTROUND;
        DwmSetWindowAttribute(
            hwnd,
            DWMWA_WINDOW_CORNER_PREFERENCE,
            &no_round as *const u32 as *mut core::ffi::c_void,
            4,
        );
        let nc_off = 0u32;
        DwmSetWindowAttribute(hwnd, DWMWA_NCRENDERING, &nc_off as *const u32 as *mut core::ffi::c_void, 4);

        if expanded {
            let d = (EXPANDED_CORNER_DIAMETER * scale).round() as i32;
            set_client_anchored_region(hwnd, d);
        } else {
            let mut crect = RECT { left: 0, top: 0, right: 0, bottom: 0 };
            if GetClientRect(hwnd, &mut crect) != 0 {
                set_client_anchored_region(hwnd, crect.bottom - crect.top);
            }
        }
        SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
    }
}

/// Apply expand/collapse geometry: exact physical size (measure-and-correct —
/// tao adds a constant +22x13 physical overshoot to every size request on this
/// setup, observed both at window birth and on set_size), top-centred position,
/// then carve the native shape. Runs on a worker thread.
fn apply_hud_geometry(window: &tauri::WebviewWindow, expanded: bool, top_margin: f64) {
    let win = window.clone();
    std::thread::spawn(move || {
        let scale = win.scale_factor().unwrap_or(1.0);
        let (w_l, h_l, top_l) = if expanded {
            (EXPANDED_W, EXPANDED_H, top_margin)
        } else {
            (PILL_W as f64, PILL_H as f64, TOP_MARGIN as f64)
        };
        // The CLIENT (webview) area is the real content surface: CSS pixels *
        // scale. tao wraps it in invisible non-client borders, so outer rect
        // targets are off by the border size — converge on CLIENT metrics.
        let target_w = (w_l * scale).round() as i32;
        let target_h = (h_l * scale).round() as i32;
        let target_y = (top_l * scale).round() as i32;

        // Measure-and-correct on CLIENT size: request outer size, observe the
        // real client rect, subtract the observed delta, retry (<=4 steps).
        let hwnd0 = win.hwnd().map(|h| h.0 as isize).unwrap_or(0);
        let mut req_w = target_w;
        let mut req_h = target_h;
        let mut actual_client = (req_w, req_h);
        for attempt in 0..4 {
            let _ = win.set_size(tauri::PhysicalSize::new(req_w as u32, req_h as u32));
            std::thread::sleep(std::time::Duration::from_millis(80));
            let mut crect = RECT { left: 0, top: 0, right: 0, bottom: 0 };
            unsafe {
                if GetClientRect(hwnd0, &mut crect) == 0 {
                    break;
                }
            }
            actual_client = (crect.right - crect.left, crect.bottom - crect.top);
            let dw = actual_client.0 - req_w;
            let dh = actual_client.1 - req_h;
            log_line(&format!(
                "resize attempt {attempt}: req={req_w}x{req_h} client={actual_client:?} target={target_w}x{target_h}"
            ));
            if (actual_client.0 - target_w).abs() <= 1 && (actual_client.1 - target_h).abs() <= 1 {
                break;
            }
            req_w = target_w - dw;
            req_h = target_h - dh;
        }

        // Position the CLIENT origin at top-centre (outer border offsets are
        // measured live, so the visible content lands exactly on target).
        let (off_x, off_y) = client_offset(hwnd0);
        if let Ok(Some(monitor)) = win.current_monitor() {
            let x = monitor.position().x
                + ((monitor.size().width as i32 - actual_client.0) / 2).max(0)
                - off_x;
            let pos = tauri::PhysicalPosition::new(x, monitor.position().y + target_y - off_y);
            if let Err(e) = win.set_position(pos) {
                log_line(&format!("set_position failed: {e}"));
            }
        }

        std::thread::sleep(std::time::Duration::from_millis(60));
        let hwnd = win.hwnd().map(|h| h.0 as isize).unwrap_or(0);
        apply_native_shape(hwnd, expanded);
        log_line(&format!(
            "geometry applied expanded={expanded} client={}x{} @scale {scale}",
            actual_client.0, actual_client.1
        ));
    });
}

/// Client-area offset inside the outer window (non-client border size).
fn client_offset(hwnd: isize) -> (i32, i32) {
    if hwnd == 0 {
        return (0, 0);
    }
    unsafe {
        let mut crect = RECT { left: 0, top: 0, right: 0, bottom: 0 };
        if GetClientRect(hwnd, &mut crect) == 0 {
            return (0, 0);
        }
        let mut pt = POINT { x: crect.left, y: crect.top };
        if ClientToScreen(hwnd, &mut pt) == 0 {
            return (0, 0);
        }
        let mut orect = RECT { left: 0, top: 0, right: 0, bottom: 0 };
        if GetWindowRect(hwnd, &mut orect) == 0 {
            return (0, 0);
        }
        (pt.x - orect.left, pt.y - orect.top)
    }
}

#[repr(C)]
struct RECT {
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
}

#[repr(C)]
struct POINT {
    x: i32,
    y: i32,
}

const SWP_NOMOVE: u32 = 0x0002;

// GetWindowRect / GetClientRect / ClientToScreen are declared in the main
// extern block above (near GetDpiForWindow).

/// Carve a rounded shape into the window's CLIENT area (not the outer rect).
///
/// tao frameless windows keep invisible non-client resize borders: the outer
/// rect is larger than the client (webview) area by a constant ~22x13 physical.
/// The previous outer-rect-anchored region therefore covered the unpainted
/// non-client bands around the webview, which DWM/WebView2 composite as a
/// WHITE halo behind the dark pill. Anchoring on the client rect confines the
/// region to exactly the painted content, eliminating the halo at every DPI.
fn set_client_anchored_region(hwnd: isize, corner_diameter: i32) {
    if hwnd == 0 {
        return;
    }
    unsafe {
        let mut crect = RECT { left: 0, top: 0, right: 0, bottom: 0 };
        if GetClientRect(hwnd, &mut crect) == 0 {
            return;
        }
        let mut pt = POINT { x: crect.left, y: crect.top };
        if ClientToScreen(hwnd, &mut pt) == 0 {
            return;
        }
        let mut orect = RECT { left: 0, top: 0, right: 0, bottom: 0 };
        if GetWindowRect(hwnd, &mut orect) == 0 {
            return;
        }
        let off_x = pt.x - orect.left;
        let off_y = pt.y - orect.top;
        let cw = crect.right - crect.left;
        let ch = crect.bottom - crect.top;
        if cw <= 0 || ch <= 0 {
            return;
        }
        // Region coordinates are window-relative: client area sits at
        // (off_x, off_y) with size (cw, ch).
        let hrgn = CreateRoundRectRgn(off_x, off_y, off_x + cw + 1, off_y + ch + 1, corner_diameter, corner_diameter);
        if hrgn != 0 {
            SetWindowRgn(hwnd, hrgn, 1);
        }
    }
}

/// Minimal SSE reader over TCP (no dependencies).
/// Skips the HTTP header block, decodes chunked transfer-encoding when present,
/// and hands every `data:` frame to the callback. Returns Err on stream end so
/// the caller can reconnect.
fn sse_read_once(
    host: &str,
    port: u16,
    on_event: &mut dyn FnMut(&str, &str),
) -> Result<(), String> {
    let target = format!("{host}:{port}");
    let addr = std::net::ToSocketAddrs::to_socket_addrs(&target)
        .map_err(|e| e.to_string())?
        .next()
        .ok_or_else(|| "no address".to_string())?;
    let mut stream = TcpStream::connect_timeout(&addr, CONNECT_TIMEOUT).map_err(|e| e.to_string())?;
    let _ = stream.set_read_timeout(Some(Duration::from_secs(30)));
    use std::io::{BufRead, BufReader, Read, Write};
    let mut reader = BufReader::new(stream.try_clone().map_err(|e| e.to_string())?);
    let req = format!(
        "GET /hud_events HTTP/1.1\r\nHost: {host}:{port}\r\nAccept: text/event-stream\r\nCache-Control: no-cache\r\n\r\n"
    );
    stream.write_all(req.as_bytes()).map_err(|e| e.to_string())?;

    // --- header block: read until blank line; note transfer-encoding ---
    let mut chunked = false;
    loop {
        let mut line = String::new();
        match reader.read_line(&mut line) {
            Ok(0) => return Err("closed before headers".to_string()),
            Ok(_) => {
                let l = line.trim_end_matches(['\r', '\n']).to_lowercase();
                if l.is_empty() {
                    break;
                }
                if l.starts_with("transfer-encoding:") && l.contains("chunked") {
                    chunked = true;
                }
            }
            Err(e) => return Err(e.to_string()),
        }
    }

    // Feed one complete SSE line into the frame parser.
    fn process_line(line: &str, data_line: &mut String, on_event: &mut dyn FnMut(&str, &str)) {
        let line = line.trim_end_matches(['\r', '\n']);
        if let Some(rest) = line.strip_prefix("data: ") {
            *data_line = rest.to_string();
        } else if line.is_empty() && !data_line.is_empty() {
            if let Ok(v) = serde_json::from_str::<serde_json::Value>(data_line) {
                let etype = v["type"].as_str().unwrap_or("").to_string();
                let data = v["data"].clone();
                if !etype.is_empty() {
                    on_event(&etype, &data.to_string());
                }
            }
            data_line.clear();
        }
        // comment lines (": connected", ": heartbeat") are ignored
    }

    let mut data_line = String::new();
    if chunked {
        // --- chunked decoding: size line, payload bytes, trailing CRLF ---
        let mut raw = Vec::new();
        loop {
            let mut size_line = String::new();
            match reader.read_line(&mut size_line) {
                Ok(0) => return Err("stream closed".to_string()),
                Ok(_) => {
                    let hex = size_line.trim().split(';').next().unwrap_or("").to_string();
                    let n = usize::from_str_radix(&hex, 16).map_err(|_| "bad chunk size")?;
                    if n == 0 {
                        return Err("chunked stream ended".to_string()); // trailers ignored
                    }
                    let mut chunk = vec![0u8; n];
                    reader.read_exact(&mut chunk).map_err(|e| e.to_string())?;
                    raw.extend_from_slice(&chunk);
                    let mut crlf = [0u8; 2];
                    let _ = reader.read_exact(&mut crlf); // trailing CRLF
                    // extract complete lines from raw buffer
                    while let Some(pos) = raw.iter().position(|&b| b == b'\n') {
                        let line_bytes: Vec<u8> = raw.drain(..=pos).collect();
                        let line = String::from_utf8_lossy(&line_bytes).to_string();
                        process_line(&line, &mut data_line, on_event);
                    }
                }
                Err(e) => return Err(e.to_string()),
            }
        }
    } else {
        // --- identity framing: plain line stream ---
        loop {
            let mut line = String::new();
            match reader.read_line(&mut line) {
                Ok(0) => return Err("stream closed".to_string()),
                Ok(_) => process_line(&line, &mut data_line, on_event),
                Err(e) => return Err(e.to_string()),
            }
        }
    }
}

/// Background loop: watch /hud_events for backend intent events (hud_toggle,
/// hud_visibility, hud_exit) and perform native window operations. Reconnects
/// with a short backoff; backend-absent errors simply retry, so the watcher
/// survives backend restarts.
fn spawn_hud_events_watcher(window: tauri::WebviewWindow, backend: tauri::Url, app: tauri::AppHandle) {
    std::thread::spawn(move || {
        let host = backend.host_str().unwrap_or("127.0.0.1").to_string();
        let port = backend.port_or_known_default().unwrap_or(80);
        // Spawn-mode liveness: if WE own a backend child and its port stays
        // closed across reconnect attempts, the backend self-exited without
        // a hud_exit event reaching us -> exit the shell (Job Object cleans
        // up). Attach mode never exits on backend absence.
        let owns_child = BACKEND_CHILD.lock().map(|g| g.is_some()).unwrap_or(false);
        let mut dead_checks: u32 = 0;
        let mut ever_connected = false;
        loop {
            let win = window.clone();
            let app2 = app.clone();
            let result = sse_read_once(&host, port, &mut |etype, data| {
                match etype {
                    "hud_toggle" => {
                        let expanded;
                        let top;
                        if let Ok(v) = serde_json::from_str::<serde_json::Value>(data) {
                            expanded = v["expanded"].as_bool().unwrap_or(false);
                            // Collapsed: keep the VERIFIED shell margin (12 logical).
                            // Expanded: honor the backend config's top margin (14).
                            top = if expanded {
                                v["expanded_geom"]["top"].as_f64().unwrap_or(TOP_MARGIN as f64)
                            } else {
                                TOP_MARGIN as f64
                            };
                        } else {
                            expanded = false;
                            top = TOP_MARGIN as f64;
                        }
                        log_line(&format!("hud_toggle received: expanded={expanded}"));
                        apply_hud_geometry(&win, expanded, top);
                    }
                    "hud_visibility" => {
                        // Ensure-visible / hide: un-minimize + show + reassert
                        // topmost WITHOUT activation/focus steal (the wake-word
                        // path expects the pill visible but must not yank focus).
                        // Mothership fleet commands may also request "hide".
                        if let Ok(v) = serde_json::from_str::<serde_json::Value>(data) {
                            match v["action"].as_str() {
                                Some("show") => {
                                log_line("hud_visibility show received");
                                let win2 = win.clone();
                                std::thread::spawn(move || {
                                    let _ = win2.unminimize();
                                    let _ = win2.show();
                                    let hwnd = win2.hwnd().map(|h| h.0 as isize).unwrap_or(0);
                                    if hwnd != 0 {
                                        unsafe {
                                            SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
                                        }
                                    }
                                    log_line("hud_visibility: ensure-visible applied");
                                });
                                }
                                Some("hide") => {
                                    log_line("hud_visibility hide received");
                                    let win2 = win.clone();
                                    std::thread::spawn(move || {
                                        let _ = win2.hide();
                                    });
                                }
                                _ => {}
                            }
                        }
                    }
                    "hud_center" => {
                        // Mothership "Center" command: re-position the pill to
                        // the top-centre of the primary display at its CURRENT
                        // size (no resize, no reshape, no focus steal).
                        log_line("hud_center received");
                        let win2 = win.clone();
                        std::thread::spawn(move || {
                            let hwnd = win2.hwnd().map(|h| h.0 as isize).unwrap_or(0);
                            if hwnd != 0 {
                                unsafe {
                                    let mut rect = RECT { left: 0, top: 0, right: 0, bottom: 0 };
                                    if GetWindowRect(hwnd, &mut rect) != 0 {
                                        let w = rect.right - rect.left;
                                        let dpi = GetDpiForWindow(hwnd);
                                        let dpi = if dpi == 0 { 96 } else { dpi };
                                        let scale = dpi as f64 / 96.0;
                                        let screen_w = GetSystemMetrics(SM_CXSCREEN);
                                        let x = ((screen_w - w) / 2).max(0);
                                        let y = (TOP_MARGIN as f64 * scale).round() as i32;
                                        SetWindowPos(hwnd, HWND_TOPMOST, x, y, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE);
                                    }
                                }
                            }
                            log_line("hud_center: pill re-centred");
                        });
                    }
                    "open_control_panel" => {
                        // Mothership Control Panel: open (or focus) Window 2.
                        log_line("open_control_panel received");
                        open_control_panel_window(&app2);
                    }
                    "open_workspace" => {
                        // Full-screen chat Workspace: open (or focus) Window 3.
                        log_line("open_workspace received");
                        open_workspace_window(&app2);
                    }
                    "workspace_minimize" => {
                        // Custom caption control: frameless Workspace minimise.
                        log_line("workspace_minimize received");
                        if let Some(w) = app2.get_webview_window("workspace") {
                            let _ = w.minimize();
                        }
                    }
                    "workspace_toggle_maximize" => {
                        // Custom caption control: restore <-> maximise.
                        log_line("workspace_toggle_maximize received");
                        if let Some(w) = app2.get_webview_window("workspace") {
                            let is_max = w.is_maximized().unwrap_or(false);
                            if is_max {
                                let _ = w.unmaximize();
                            } else {
                                let _ = w.maximize();
                            }
                        }
                    }
                    "workspace_close" => {
                        // Custom caption control: close the Workspace window only
                        // (the Island Pill and backend keep running).
                        log_line("workspace_close received");
                        if let Some(w) = app2.get_webview_window("workspace") {
                            let _ = w.close();
                        }
                    }
                    "control_panel_minimize" => {
                        // Custom caption control: frameless panel minimise.
                        log_line("control_panel_minimize received");
                        if let Some(w) = app2.get_webview_window("control-panel") {
                            let _ = w.minimize();
                        }
                    }
                    "control_panel_close" => {
                        // Custom caption control: close the panel window only
                        // (the Island Pill, Workspace and backend keep running).
                        log_line("control_panel_close received");
                        if let Some(w) = app2.get_webview_window("control-panel") {
                            let _ = w.close();
                        }
                    }
                    "hud_exit" => {
                        // Clean application exit on the main thread. RunEvent::Exit
                        // then runs shutdown_backend_child() (Job Object closes ->
                        // owned child dies; attach-mode backends are untouched).
                        log_line("hud_exit received -> requesting app exit");
                        app2.exit(0);
                    }
                    _ => {}
                }
            });
            match result {
                Ok(()) => {
                    ever_connected = true;
                    dead_checks = 0;
                    log_line("hud_events watcher: stream ended -> reconnecting in 2s");
                }
                Err(e) => {
                    // Spawn-mode liveness: only AFTER we have seen a live
                    // stream once — during backend boot the port is closed
                    // legitimately. If we OWN the child and its port stays
                    // dead across retries, it self-exited without hud_exit
                    // reaching us -> exit the shell (Job Object cleans up).
                    // Attach mode never exits on backend absence.
                    if ever_connected && owns_child && !backend_port_open(&backend) {
                        dead_checks += 1;
                        if dead_checks >= 3 {
                            log_line("owned backend dead across retries -> exiting shell");
                            app2.exit(0);
                            return;
                        }
                    } else {
                        dead_checks = 0;
                    }
                    log_line(&format!("hud_events watcher: {e} -> reconnecting in 2s"));
                }
            }
            std::thread::sleep(Duration::from_secs(2));
        }
    });
}

// ============================================================================
// MOTHERSHIP CONTROL PANEL — dedicated second native window (Window 2)
// ============================================================================
// A real desktop control panel: 1160x760, centred, resizable, frameless with
// its own Obsidian caption bar. Completely distinct from the frameless
// 220x38 Island Pill — the pill's shaping, geometry authority and SSE watcher
// are untouched. The panel lives at the backend's /control route (same
// host:port as /hud).

/// Derive the /control URL from the configured backend URL's scheme+host+port.
fn control_panel_url() -> String {
    backend_page_url("/control")
}

/// Derive the /workspace URL from the configured backend URL.
fn workspace_url() -> String {
    backend_page_url("/workspace")
}

/// Keep "scheme://host:port" from the configured backend URL and append a path.
fn backend_page_url(path: &str) -> String {
    let base = backend_url();
    let trimmed = base.trim_end_matches('/');
    match trimmed.rfind('/') {
        // keep "scheme://host:port" (strip the trailing "/hud" path)
        Some(idx) if idx >= 7 => format!("{}{}", &trimmed[..idx], path),
        _ => format!("http://127.0.0.1:5000{}", path),
    }
}

fn open_control_panel_window(app: &AppHandle) {
    // Already open? Just raise it.
    if let Some(win) = app.get_webview_window("control-panel") {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
        log_line("control-panel: existing window shown/focused");
        return;
    }
    let url = match control_panel_url().parse::<tauri::Url>() {
        Ok(u) => u,
        Err(e) => {
            log_line(&format!("control-panel URL parse failed: {e}"));
            return;
        }
    };
    // Window creation must happen on the main thread; the SSE watcher and the
    // Tauri command both funnel through here.
    let app2 = app.clone();
    let result = app.run_on_main_thread(move || {
        match WebviewWindowBuilder::new(&app2, "control-panel", WebviewUrl::External(url))
            .title("L.E.O. — Mothership Control Panel")
            .inner_size(1160.0, 760.0)
            .min_inner_size(980.0, 640.0)
            .center()
            .decorations(false)
            .resizable(true)
            .build()
        {
            Ok(_) => log_line("control-panel window created (1160x760, frameless, resizable)"),
            Err(e) => log_line(&format!("control-panel build failed: {e}")),
        }
    });
    if let Err(e) = result {
        log_line(&format!("control-panel scheduling failed: {e}"));
    }
}

/// Tauri command: open (or focus) the Mothership Control Panel window.
#[tauri::command]
fn open_control_panel(app: AppHandle) {
    open_control_panel_window(&app);
}

// ============================================================================
// WORKSPACE — full-screen chat window (Window 3)
// ============================================================================
// Claude/ChatGPT-style conversation app: 1360x860, centred, resizable,
// frameless (custom Obsidian titlebar) and MAXIMIZED. Completely separate from
// the frameless pill and the 1160x760 control panel.

fn open_workspace_window(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("workspace") {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
        log_line("workspace: existing window shown/focused");
        return;
    }
    let url = match workspace_url().parse::<tauri::Url>() {
        Ok(u) => u,
        Err(e) => {
            log_line(&format!("workspace URL parse failed: {e}"));
            return;
        }
    };
    let app2 = app.clone();
    let result = app.run_on_main_thread(move || {
        match WebviewWindowBuilder::new(&app2, "workspace", WebviewUrl::External(url))
            .title("L.E.O. — Workspace")
            .inner_size(1360.0, 860.0)
            .min_inner_size(980.0, 640.0)
            .decorations(false)
            .resizable(true)
            .maximized(true)
            .build()
        {
            Ok(_) => log_line("workspace window created (1360x860, maximized, frameless)"),
            Err(e) => log_line(&format!("workspace build failed: {e}")),
        }
    });
    if let Err(e) = result {
        log_line(&format!("workspace scheduling failed: {e}"));
    }
}

/// Tauri command: open (or focus) the full-screen Workspace window.
#[tauri::command]
fn open_workspace(app: AppHandle) {
    open_workspace_window(&app);
}

/// Tauri command: expand to the conversational HUD (native geometry only;
/// the frontend learns about it via the SSE hud_toggle event).
#[tauri::command]
fn expand_hud(window: tauri::WebviewWindow) {
    apply_hud_geometry(&window, true, TOP_MARGIN as f64);
}

/// Tauri command: collapse to the pill.
#[tauri::command]
fn collapse_hud(window: tauri::WebviewWindow) {
    apply_hud_geometry(&window, false, TOP_MARGIN as f64);
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let url: tauri::Url = backend_url().parse().expect("invalid LEO_TAURI_BACKEND_URL");
    log_line(&format!("=== L.E.O. HUD shell starting, backend url={url} ==="));

    tauri::Builder::default()
        .on_page_load(|webview, _payload| {
            // Shell-only pill sizing override, injected into every page load
            // (splash + Flask HUD after navigation).
            //
            // The Flask HUD page (.hud-card) is designed for the pywebview window
            // (260x44). The Tauri window is born slightly larger than its logical
            // config (352x70 physical at 150% DPI), so width/height:100% makes the
            // card fill the whole window with 22px-radius corners -> visible
            // square-ish corners. Constraining the collapsed card to the verified
            // 220x38 CSS pill (330x57 physical) with an always-stadium radius
            // restores the PoC-verified silhouette. Collapsed state only: the
            // expanded HUD (:not(.expanded) guard) is unaffected, and this script
            // never runs in the pywebview app, so leo_frontend.html stays valid
            // for both hosts.
            let _ = webview.eval(
                "(function () { \
                    var inject = function () { \
                        if (document.getElementById('leo-shell-pill-css')) return; \
                        var s = document.createElement('style'); \
                        s.id = 'leo-shell-pill-css'; \
                        s.textContent = '.hud-card:not(.expanded){width:220px !important;height:38px !important;border-radius:9999px !important;} html,body{background:transparent !important;}'; \
                        document.documentElement.appendChild(s); \
                    }; \
                    if (document.readyState === 'loading') { \
                        document.addEventListener('DOMContentLoaded', inject); \
                    } else { \
                        inject(); \
                    } \
                })();",
            );
        })
        .setup(move |app| {
            let app_handle = app.handle().clone();
            ensure_backend_child(&url);
            if let Some(window) = app.get_webview_window("main") {
                let hwnd = window.hwnd().map(|h| h.0 as isize).unwrap_or(0);
                config_window(hwnd);
                wait_for_backend_then_navigate(window.clone(), url.clone());
                spawn_hud_events_watcher(window, url.clone(), app_handle);
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            expand_hud,
            collapse_hud,
            open_control_panel,
            open_workspace
        ])
        .build(tauri::generate_context!())
        .expect("error while building L.E.O. HUD shell")
        .run(|_app, event| {
            if let tauri::RunEvent::Exit = event {
                shutdown_backend_child();
                log_line("=== L.E.O. HUD shell exited ===");
            }
        });
}
