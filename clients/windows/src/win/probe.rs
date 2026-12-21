//! Process identity (OpenProcess plus GetProcessTimes) and the top-level
//! window list (EnumWindows, visible, not cloaked). The decisions are in
//! [`crate::winlist`]; this only reads the raw values.

use std::ffi::c_void;

use freefall_client_core::privacy::{ProcessProbe, TargetBinding, WindowInfo};
use windows::Win32::Foundation::{CloseHandle, FILETIME, HANDLE, HWND, LPARAM, RECT, WAIT_TIMEOUT};
use windows::Win32::Graphics::Dwm::{DWMWA_CLOAKED, DWMWA_EXTENDED_FRAME_BOUNDS, DwmGetWindowAttribute};
use windows::Win32::System::Threading::{
    GetProcessTimes, OpenProcess, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE,
    QueryFullProcessImageNameW, WaitForSingleObject,
};
use windows::Win32::UI::WindowsAndMessaging::{
    EnumChildWindows, EnumWindows, GWL_EXSTYLE, GetClassNameW, GetWindowLongPtrW, GetWindowRect, GetWindowTextW,
    GetWindowThreadProcessId, IsIconic, IsWindowVisible, WS_EX_APPWINDOW, WS_EX_TOOLWINDOW,
};
use windows::core::{BOOL, PWSTR};

use crate::winlist::{self, RawWindow};

struct Process(HANDLE);

impl Drop for Process {
    fn drop(&mut self) {
        // SAFETY: the handle came from OpenProcess and is closed once.
        unsafe {
            let _ = CloseHandle(self.0);
        }
    }
}

fn open(pid: u32) -> Option<Process> {
    if pid == 0 {
        return None;
    }
    // SAFETY: query access plus SYNCHRONIZE (to tell a live process from an
    // exited one); the handle is owned by Process.
    unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE, false, pid) }
        .ok()
        .map(Process)
}

/// The creation time of a running process (FILETIME ticks), None when the
/// pid is gone, has exited, or cannot be opened.
pub fn start_time(pid: u32) -> Option<u64> {
    let p = open(pid)?;
    // A process object outlives its process while anyone holds a handle.
    // Signalled means exited. (GetProcessTimes' exit time is undefined while
    // the process runs, so it cannot answer this.)
    // SAFETY: a zero timeout wait on a handle we own.
    if unsafe { WaitForSingleObject(p.0, 0) } != WAIT_TIMEOUT {
        return None;
    }
    let (mut created, mut exited, mut kernel, mut user) = (
        FILETIME::default(),
        FILETIME::default(),
        FILETIME::default(),
        FILETIME::default(),
    );
    // SAFETY: four valid out pointers for the duration of the call.
    unsafe { GetProcessTimes(p.0, &mut created, &mut exited, &mut kernel, &mut user) }.ok()?;
    let t = winlist::filetime(created.dwLowDateTime, created.dwHighDateTime);
    (t != 0).then_some(t)
}

/// [`start_time`] remembered per pid for one read (a tree has thousands of
/// nodes from a handful of processes).
pub fn memo_start_time() -> impl Fn(u32) -> Option<u64> {
    winlist::memo_by_pid(start_time)
}

/// Full image path of a process (for `--private NAME`).
pub fn image_path(pid: u32) -> Option<String> {
    let p = open(pid)?;
    let mut buf = vec![0u16; 1024];
    let mut len = buf.len() as u32;
    // SAFETY: buf holds len u16s; len is updated to the written length.
    unsafe { QueryFullProcessImageNameW(p.0, PROCESS_NAME_WIN32, PWSTR(buf.as_mut_ptr()), &mut len) }.ok()?;
    Some(String::from_utf16_lossy(&buf[..len as usize]))
}

pub fn hwnd(raw: isize) -> HWND {
    HWND(raw as *mut c_void)
}

pub fn pid_of(h: HWND) -> u32 {
    let mut pid = 0u32;
    // SAFETY: valid out pointer; an invalid hwnd yields pid 0.
    unsafe { GetWindowThreadProcessId(h, Some(&mut pid)) };
    pid
}

unsafe extern "system" fn collect(h: HWND, lparam: LPARAM) -> BOOL {
    // SAFETY: lparam is the &mut Vec<HWND> passed to EnumWindows or
    // EnumChildWindows below, alive for the call.
    let out = unsafe { &mut *(lparam.0 as *mut Vec<HWND>) };
    out.push(h);
    BOOL(1)
}

/// Background text without a focus/caret can only go to a single visible
/// Win32 edit control. Never guess among fields or redirect a password.
pub fn text_child(top: HWND, target: TargetBinding) -> Result<Option<HWND>, String> {
    use windows::Win32::UI::Input::KeyboardAndMouse::IsWindowEnabled;
    use windows::Win32::UI::WindowsAndMessaging::{GetWindowLongPtrW, GWL_STYLE};
    let mut children = Vec::<HWND>::new();
    // SAFETY: the synchronous enumeration borrows our local vector only here.
    let _ = unsafe { EnumChildWindows(Some(top), Some(collect), LPARAM(&mut children as *mut _ as isize)) };
    let mut candidate = None;
    for child in children {
        if pid_of(child) != target.pid || !unsafe { IsWindowVisible(child) }.as_bool() { continue; }
        let name = class_name(child).to_ascii_lowercase();
        if !matches!(name.as_str(), "edit" | "richedit" | "richedit20w" | "richedit50w" | "richeditd2dpt" | "notepadtextbox") {
            continue;
        }
        // SAFETY: read-only queries on the candidate control.
        let style = unsafe { GetWindowLongPtrW(child, GWL_STYLE) } as u32;
        if style == 0 || style & 0x20 != 0 {
            return Err("type_target_uncertain: use a numbered field".into());
        }
        if style & 0x800 != 0 || !unsafe { IsWindowEnabled(child) }.as_bool() { continue; }
        if candidate.is_some() || !within_editor_scope(child, target.pid) {
            return Err("type_target_uncertain: use a numbered field".into());
        }
        candidate = Some(child);
    }
    Ok(candidate)
}

/// Every top-level window, topmost first.
pub fn raw_windows() -> Vec<RawWindow> {
    let mut hwnds: Vec<HWND> = Vec::new();
    // SAFETY: the callback only pushes into `hwnds`, which outlives the call.
    if unsafe { EnumWindows(Some(collect), LPARAM(&mut hwnds as *mut Vec<HWND> as isize)) }.is_err() {
        return Vec::new();
    }
    hwnds.into_iter().map(raw_window).collect()
}

pub fn class_name(h: HWND) -> String {
    let mut buf = [0u16; 256];
    // SAFETY: buf is a valid out buffer; a stale handle yields 0 characters.
    let n = unsafe { GetClassNameW(h, &mut buf) };
    String::from_utf16_lossy(&buf[..n.max(0) as usize])
}

/// A window's title (only read to list the windows `--private NAME`
/// considered when none matched).
pub fn title(raw: isize) -> String {
    let mut buf = [0u16; 256];
    // SAFETY: buf is a valid out buffer; a stale handle yields 0 characters.
    let n = unsafe { GetWindowTextW(hwnd(raw), &mut buf) };
    String::from_utf16_lossy(&buf[..n.max(0) as usize])
}

/// A Store app frame's child windows as (class, pid, hwnd); empty for any
/// other window (only the frame is ever re-attributed, see winlist::owner).
fn hosted(h: HWND, class: &str) -> Vec<(String, u32, isize)> {
    if class != winlist::FRAME_HOST_CLASS {
        return Vec::new();
    }
    let mut children: Vec<HWND> = Vec::new();
    // SAFETY: the callback only pushes into `children`, which outlives the call.
    let _ = unsafe { EnumChildWindows(Some(h), Some(collect), LPARAM(&mut children as *mut Vec<HWND> as isize)) };
    children
        .into_iter()
        .map(|c| (class_name(c), pid_of(c), c.0 as isize))
        .collect()
}

/// The app process a top-level window belongs to, and the window UI
/// Automation starts from (a Store app's CoreWindow, else the window).
pub fn owner_of(h: HWND) -> (u32, isize) {
    let class = class_name(h);
    let pid = pid_of(h);
    let raw = RawWindow {
        hwnd: h.0 as isize,
        pid,
        hosted: hosted(h, &class),
        frame_host: frame_host(pid, &class),
        class,
        ..Default::default()
    };
    winlist::owner(&raw)
}

/// The window's process is ApplicationFrameHost.exe; only asked for windows
/// of the Store frame class (an image path read per frame, not per window).
fn frame_host(pid: u32, class: &str) -> bool {
    class == winlist::FRAME_HOST_CLASS && image_path(pid).is_some_and(|p| winlist::is_frame_host_image(&p))
}

fn raw_window(h: HWND) -> RawWindow {
    // SAFETY: read-only queries on a window handle; a stale handle fails harmlessly.
    unsafe {
        let mut cloaked = 0u32;
        let cloaked =
            DwmGetWindowAttribute(h, DWMWA_CLOAKED, &mut cloaked as *mut u32 as *mut c_void, 4).is_ok() && cloaked != 0;
        let mut r = RECT::default();
        if DwmGetWindowAttribute(
            h,
            DWMWA_EXTENDED_FRAME_BOUNDS,
            &mut r as *mut RECT as *mut c_void,
            size_of::<RECT>() as u32,
        )
        .is_err()
        {
            let _ = GetWindowRect(h, &mut r);
        }
        let ex = GetWindowLongPtrW(h, GWL_EXSTYLE) as u32;
        let class = class_name(h);
        let pid = pid_of(h);
        RawWindow {
            hwnd: h.0 as isize,
            pid,
            hosted: hosted(h, &class),
            frame_host: frame_host(pid, &class),
            class,
            visible: IsWindowVisible(h).as_bool(),
            cloaked,
            iconic: IsIconic(h).as_bool(),
            tool: ex & WS_EX_TOOLWINDOW.0 != 0 && ex & WS_EX_APPWINDOW.0 == 0,
            bounds: [r.left, r.top, r.right, r.bottom],
        }
    }
}

/// Visible top-level windows with their app instance, topmost first.
pub fn windows() -> Vec<(isize, WindowInfo)> {
    // One read: remember each pid's start time instead of opening the same
    // process again for every window it owns.
    let start_times = memo_start_time();
    let mut raw = raw_windows();
    if let Some((root, pid)) = selected_window() {
        // Limit both WGC composition and UIA to the selected top level and its
        // owned menus/dialogs. Sibling workbooks or browser windows stay out.
        raw.retain(|w| w.pid != pid || belongs_to_root(hwnd(w.hwnd), root, pid));
    }
    if tia_project().is_some() {
        // TIA draws a transparent, layered 9-pixel resize grip over a modal
        // window's bottom right. It is not a standalone capture surface on
        // Windows 10. Leave the entire underlying dialog and its UIA intact.
        let grips: Vec<_> = raw.iter().filter(|g| {
            g.tool && g.on_screen() && g.class.starts_with("WindowsForms10.Window.8.app.")
                && g.bounds[2] - g.bounds[0] == 9 && g.bounds[3] - g.bounds[1] == 9
                && caption(hwnd(g.hwnd)).is_empty()
                && unsafe { GetWindowLongPtrW(hwnd(g.hwnd), GWL_EXSTYLE) } == 0x800a8
                && raw.iter().any(|dlg| {
                    dlg.pid == g.pid && dlg.class == g.class && dlg.on_screen() && !dlg.tool
                        && at_resize_corner(g.bounds, dlg.bounds)
                        && unsafe {
                            use windows::Win32::UI::WindowsAndMessaging::{GetWindow, GW_OWNER};
                            GetWindow(hwnd(dlg.hwnd), GW_OWNER).is_ok_and(|p| is_scoped_main(p, dlg.pid))
                        }
                })
        }).map(|g| g.hwnd).collect();
        raw.retain(|w| !grips.contains(&w.hwnd));
    }
    winlist::window_infos(&raw, &start_times)
}

fn at_resize_corner(g: [i32; 4], d: [i32; 4]) -> bool {
    d[2] - d[0] > 64 && d[3] - d[1] > 64 && g == [d[2]-8, d[3]-8, d[2]+1, d[3]+1]
}

/// The real process probe for the frame guard.
pub struct WinProbe;

impl ProcessProbe for WinProbe {
    fn start_time(&self, pid: u32) -> Option<u64> {
        start_time(pid)
    }
    /// The app of the foreground window (a Store app, not its frame host).
    fn frontmost(&self) -> Option<TargetBinding> {
        // SAFETY: no preconditions; a null handle when no window is in front.
        let h = unsafe { windows::Win32::UI::WindowsAndMessaging::GetForegroundWindow() };
        if h.is_invalid() {
            return None;
        }
        let (pid, _) = owner_of(h);
        start_time(pid).map(|start_time| TargetBinding { pid, start_time })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_live_process_has_a_stable_start_time_and_an_exited_one_has_none() {
        let me = std::process::id();
        let t = start_time(me).expect("own start time");
        assert_eq!(start_time(me), Some(t), "the same instance answers the same time");
        assert!(image_path(me).unwrap().to_ascii_lowercase().ends_with(".exe"));

        let mut child = std::process::Command::new("cmd")
            .args(["/C", "exit 0"])
            .spawn()
            .unwrap();
        let pid = child.id();
        child.wait().unwrap();
        // `child` still holds its handle, so the pid cannot be reused yet:
        // the exited process must answer None anyway. (From public #75.)
        assert_eq!(start_time(pid), None);
        assert_eq!(start_time(0), None);
    }

    #[test]
    fn an_ordinary_window_is_its_own_owner() {
        for w in raw_windows()
            .into_iter()
            .filter(|w| w.class != winlist::FRAME_HOST_CLASS)
            .take(20)
        {
            assert_eq!(owner_of(hwnd(w.hwnd)), (w.pid, w.hwnd));
        }
    }
}

// A managed private session can opt a specific TIA project into navigation
// mode. Only the matching main window is scoped. Menus and dialogs still
// receive their own full UIA trees. Explicit engineering queries are unchanged.
fn tia_stem(path: &std::path::Path) -> Option<String> {
    let ext = path.extension()?.to_str()?.to_ascii_lowercase();
    if !matches!(ext.as_str(), "ap16" | "ap17" | "ap18" | "ap19" | "ap20" | "ap21") {
        return None;
    }
    Some(path.with_extension("").to_str()?.to_owned())
}

// The verified binding is passed to this private process, never persisted globally.
fn tia_project() -> Option<&'static str> {
    static TITLE: std::sync::OnceLock<Option<String>> = std::sync::OnceLock::new();
    TITLE.get_or_init(|| {
        if std::env::var("FF_MANAGED_LOOPBACK").as_deref() != Ok("1") {return None;}
        let path = std::path::PathBuf::from(std::env::var_os("FF_TIA_PROJECT")?);
        if !path.is_absolute() || !path.is_file() {return None;}
        tia_stem(&path)
    }).as_deref()
}

pub fn selected_window() -> Option<(HWND, u32)> {
    if std::env::var_os("FF_WINDOW_HWND").is_none() { return None; }
    let id = std::env::var("FF_WINDOW_HWND").ok().and_then(|v| v.parse().ok()).unwrap_or(0);
    let pid = std::env::var("FF_ENGINEERING_PID").ok().and_then(|v| v.parse().ok()).unwrap_or(0);
    Some((hwnd(id), pid))
}

fn belongs_to_root(h: HWND, root: HWND, pid: u32) -> bool {
    use windows::Win32::UI::WindowsAndMessaging::{GetAncestor, GA_ROOTOWNER};
    if root.is_invalid() || pid == 0 || pid_of(h) != pid || pid_of(root) != pid {
        return false;
    }
    // SAFETY: read-only query, no activation or focus changes.
    h == root || unsafe { GetAncestor(h, GA_ROOTOWNER) == root }
}

pub fn editor_valid(pid: u32) -> bool {
    if let Some((root, expected)) = selected_window()
        && (expected != pid || !belongs_to_root(root, root, pid) || !unsafe { IsWindowVisible(root).as_bool() }) {
        return false;
    }
    if std::env::var_os("FF_TIA_PROJECT").is_none() {return true;}
    let Some(raw) = std::env::var("FF_TIA_HWND").ok().and_then(|s| s.parse::<isize>().ok()) else {return false};
    let h = hwnd(raw);
    is_scoped_main(h,pid)
}

fn caption(h: HWND) -> String {
    let mut buf = [0u16; 1024];
    // SAFETY: GetWindowTextW only reads a caption into a bounded buffer.
    let n = unsafe { windows::Win32::UI::WindowsAndMessaging::GetWindowTextW(h, &mut buf) };
    if n <= 0 || n as usize == buf.len() - 1 { return String::new(); }
    String::from_utf16_lossy(&buf[..n as usize])
}

fn tia_main(exe: &str, title: &str, project: &str) -> bool {
    std::path::Path::new(exe).file_name().and_then(|v| v.to_str())
        .is_some_and(|v| v.eq_ignore_ascii_case("Siemens.Automation.Portal.exe"))
        && !project.is_empty()
        && (title.trim().eq_ignore_ascii_case(project) || title.strip_prefix("Siemens")
            .and_then(|s| s.trim_start().strip_prefix('-'))
            .is_some_and(|s| s.trim().eq_ignore_ascii_case(project)))
}

fn is_scoped_main(h: HWND, pid: u32) -> bool {
    let Some(project) = tia_project() else { return false };
    pid_of(h) == pid && image_path(pid).is_some_and(|exe| tia_main(&exe, &caption(h), project))
}

/// TIA's owned WinForms dropdowns do not implement GraphicsCaptureItem on
/// Windows 10. Restrict the alternative renderer to this exact window type
/// and an already verified project. Never render a protected window.
pub fn tia_dropdown(h: HWND, pid: u32) -> bool {
    use windows::Win32::UI::WindowsAndMessaging::{GetWindow, GetWindowDisplayAffinity, GW_OWNER};
    if tia_project().is_none() || pid_of(h) != pid {
        return false;
    }
    let name = class_name(h);
    let menu = name.starts_with("WindowsForms10.Window.808.app.");
    let dialog = name.starts_with("WindowsForms10.Window.8.app.");
    if !menu && !dialog { return false; }
    let allowed = |window: HWND| {
        let mut affinity = u32::MAX;
        // SAFETY: query only, no changes to display affinity or ownership.
        unsafe {
            IsWindowVisible(window).as_bool()
                && GetWindowDisplayAffinity(window, &mut affinity).is_ok() && affinity == 0
        }
    };
    // SAFETY: read only. Owned tool strips may use a hidden WinForms owner.
    let Ok(owner) = (unsafe { GetWindow(h, GW_OWNER) }) else { return false };
    if dialog {
        return !owner.is_invalid() && is_scoped_main(owner, pid) && allowed(owner) && allowed(h);
    }
    !owner.is_invalid() && pid_of(owner) == pid && allowed(h)
        && windows().into_iter().any(|(id, w)| {
            w.owner.pid == pid && w.on_screen && is_scoped_main(hwnd(id), pid) && allowed(hwnd(id))
        })
}

fn navigator(h: HWND, pid: u32) -> Option<HWND> {
    let mut children = Vec::<HWND>::new();
    // SAFETY: EnumChildWindows invokes collect synchronously. Recheck the
    // process, parent, and visibility on this frame, never reuse old HWNDs.
    let _ = unsafe { EnumChildWindows(Some(h), Some(collect), LPARAM(&mut children as *mut _ as isize)) };
    let mut panels = children.into_iter().filter(|&c| {
        pid_of(c) == pid && unsafe { IsWindowVisible(c).as_bool() }
            && caption(c).ends_with(".ProjectNavigatorViewFrame")
            && unsafe { windows::Win32::UI::WindowsAndMessaging::IsChild(h, c).as_bool() }
    });
    let only = panels.next()?;
    panels.next().is_none().then_some(only)
}

/// Coordinate/keyboard actions must stay within the scoped main-window
/// subtree. A separate popup is checked normally against the bound process.
pub fn within_editor_scope(c: HWND, pid: u32) -> bool {
    use windows::Win32::UI::WindowsAndMessaging::{GetAncestor, GA_ROOT, IsChild};
    if !editor_valid(pid) {return false;}
    if let Some((root, _)) = selected_window()
        && !belongs_to_root(c, root, pid) { return false; }
    if tia_project().is_none() { return true; }
    // SAFETY: read-only queries for the destination already checked by input.
    let root = unsafe { GetAncestor(c, GA_ROOT) };
    !root.is_invalid() && (!is_scoped_main(root, pid) ||
        navigator(root, pid).is_some_and(|p| p == c || unsafe { IsChild(p, c).as_bool() }))
}

#[cfg(test)]
mod tia_tests {
    use super::tia_main;
    #[test]
    fn supported_tia_versions_derive_the_stem_from_the_current_session() {
        for version in 16..=21 {
            let file = format!("cell.test.AP{version}");
            assert_eq!(super::tia_stem(std::path::Path::new(&file)).as_deref(), Some("cell.test"));
        }
        assert!(super::tia_stem(std::path::Path::new("x.ap20.bak")).is_none());
    }
    #[test]
    fn only_exact_grip_geometry_matches() {
        let dlg = [100, 200, 900, 600];
        assert!(super::at_resize_corner([892,592,901,601], dlg));
        assert!(!super::at_resize_corner([892,512,901,521], dlg));
        assert!(!super::at_resize_corner([821,561,901,601], dlg));
        assert!(!super::at_resize_corner(dlg, dlg));
    }
    #[test]
    fn scope_is_exact_and_excludes_other_projects_and_popups() {
        let exe = r"C:\TIA\Siemens.Automation.Portal.exe";
        let path = r"D:\Factory\Cell\Cell";
        let title = format!("Siemens  -  {path}");
        assert!(tia_main(exe, &title, path));
        assert!(!tia_main(exe, &format!("{title}_COPY"), path));
        assert!(!tia_main("other.exe", &title, path));
        assert!(!tia_main(exe, "Certificate", path));
        assert!(!tia_main(exe, &title, ""));
    }
}

/// Restrict a configured editor to its visible navigation controls.
pub fn editor_roots(h: HWND, pid: u32) -> Vec<HWND> {
    // Optional cache root, only under the live private editor, never on a
    // different process. The full image and target binding remain private.
    if let Ok(raw) = std::env::var("FF_ENGINEERING_PANEL") {
        let Ok(value) = raw.parse::<isize>() else { return vec![]; };
        let child = hwnd(value);
        // SAFETY: only inspect handles. Reject missing or reparented panels.
        let visible_child = unsafe {
            windows::Win32::UI::WindowsAndMessaging::IsChild(h, child).as_bool()
                && IsWindowVisible(child).as_bool()
        };
        return if visible_child && pid_of(child) == pid { vec![child] } else { vec![] };
    }
    if is_scoped_main(h, pid) {
        return vec![navigator(h, pid).unwrap_or(h)];
    }
    if class_name(h) != "EasyBuilderPro" || std::env::var_os("FF_EB_TAB_SCOPE").as_deref() != Some(std::ffi::OsStr::new("1")) {
        return vec![h];
    }
    let mut children = Vec::<HWND>::new();
    // SAFETY: EnumChildWindows is synchronous and children outlives the callback.
    let _ = unsafe { EnumChildWindows(Some(h), Some(collect), LPARAM(&mut children as *mut Vec<HWND> as isize)) };
    children.into_iter().filter(|&c| {
        pid_of(c) == pid && class_name(c).starts_with("BCGPTabWnd:") && unsafe { IsWindowVisible(c).as_bool() }
    }).collect()
}
