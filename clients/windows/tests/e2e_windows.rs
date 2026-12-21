//! End to end on a real Windows desktop (the windows-latest runner): the real
//! backends against the Win32 fixture app and the real brain with a scripted
//! fake model. Private mode, background mode: the client reads the fixture's
//! UI Automation tree, the scripted planner types into the Name field and
//! presses the button by element number, and the fixture reports the press.
//! Also: a full-screen frame, and the hooks seeing Esc twice.
//!
//! These inject input and capture the screen, so they only run when
//! FREEFALL_WINDOWS_E2E=1 (CI sets it); elsewhere they return at once. With
//! it set, the Private-mode test needs FREEFALL_PYTHON pointing at a Python
//! with the brain installed, and fails without it rather than skipping.
#![cfg(windows)]

use std::cell::RefCell;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::rc::Rc;
use std::sync::mpsc::{Receiver, channel};
use std::time::{Duration, Instant};

use freefall_client_core::backend::{Accessibility, AxAction, Capture, Frame};
use freefall_client_core::privacy::{self, AxNode, CapturePlan, CaptureScope, TargetBinding, WindowInfo};
use freefall_client_core::protocol::{AxElement, BrainEvent, DisplayInfo, Mode};
use freefall_client_core::safety::{Decision, InputArbiter};
use freefall_client_core::transport::WsTransport;
use freefall_client_core::{Client, ClientConfig};
use freefall_windows::{CLIENT_NAME, win};

const SECRET: &str = "fixture-secret-7f3a";

fn enabled() -> bool {
    if std::env::var("FREEFALL_WINDOWS_E2E").as_deref() != Ok("1") {
        eprintln!("skipped: set FREEFALL_WINDOWS_E2E=1 on a Windows desktop you can give to the test");
        return false;
    }
    true
}

/// The UIA target for a synthetic dialog, menu or list is this process itself.
/// Give each fixture its own PID and COM lifetime. Otherwise the target can
/// include another test's windows and retain providers for a destroyed HWND.
fn isolated_window_test(name: &str) -> bool {
    const CHILD: &str = "FREEFALL_WINDOW_FIXTURE";
    if !enabled() {
        return false;
    }
    if std::env::var(CHILD).as_deref() == Ok(name) {
        return true;
    }
    let status = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", name, "--nocapture", "--test-threads=1"])
        .env(CHILD, name)
        .status()
        .expect("launch scoped Win32 fixture");
    assert!(status.success(), "{name} failed with {status}");
    false
}

fn repo() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..")
}

struct Proc(Child);

impl Drop for Proc {
    fn drop(&mut self) {
        drop(self.0.stdin.take());
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn lines(child: &mut Child) -> Receiver<String> {
    let (tx, rx) = channel();
    let out = child.stdout.take().unwrap();
    std::thread::spawn(move || {
        for line in BufReader::new(out).lines().map_while(Result::ok) {
            if tx.send(line).is_err() {
                break;
            }
        }
    });
    rx
}

/// The real brain with the scripted fake model, reading its replies from `script`.
/// Only called once `enabled()`: with FREEFALL_WINDOWS_E2E=1 a missing
/// FREEFALL_PYTHON fails the test, so a CI step without it cannot pass by
/// skipping.
fn brain(script: &PathBuf) -> (Proc, String) {
    let python = std::env::var("FREEFALL_PYTHON")
        .expect("FREEFALL_WINDOWS_E2E=1 needs FREEFALL_PYTHON: a Python with the brain installed");
    let root = repo();
    let data = root.join(".scratch").join("fake-brain-windows");
    std::fs::create_dir_all(&data).unwrap();
    let mut child = Command::new(python)
        .arg(root.join("clients").join("scripts").join("fake_brain.py"))
        .args(["--provider", "fake:scripted", "--data-dir"])
        .arg(&data)
        .current_dir(&root)
        .env("FREEFALL_FAKE_SCRIPT_FILE", script)
        .env_remove("OPENAI_API_KEY")
        .env_remove("ANTHROPIC_API_KEY")
        .env_remove("GEMINI_API_KEY")
        .env_remove("OPENROUTER_API_KEY")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .expect("start the fake brain");
    let rx = lines(&mut child);
    let line = rx
        .recv_timeout(Duration::from_secs(30))
        .expect("fake brain printed no port");
    let port = line
        .trim()
        .strip_prefix("PORT ")
        .unwrap_or_else(|| panic!("fake brain said {line:?}"))
        .to_string();
    (Proc(child), format!("ws://127.0.0.1:{port}/v1/session"))
}

struct Fixture {
    _proc: Proc,
    pid: u32,
    out: Receiver<String>,
}

fn fixture() -> Fixture {
    let mut child = Command::new(env!("CARGO_BIN_EXE_freefall-fixture"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .expect("start the fixture");
    let out = lines(&mut child);
    let ready = out.recv_timeout(Duration::from_secs(10)).expect("fixture not ready");
    let pid = ready
        .strip_prefix("ready pid=")
        .and_then(|p| p.parse().ok())
        .unwrap_or_else(|| panic!("{ready:?}"));
    Fixture {
        _proc: Proc(child),
        pid,
        out,
    }
}

/// The fixture as a Private-mode target, once its window is there.
fn bound(fx: &Fixture) -> TargetBinding {
    let deadline = Instant::now() + Duration::from_secs(10);
    let target = loop {
        match win::find_target("freefall-fixture") {
            Ok(t) => break t,
            Err(e) if Instant::now() > deadline => panic!("{e}"),
            Err(_) => std::thread::sleep(Duration::from_millis(100)),
        }
    };
    assert_eq!(target.pid, fx.pid);
    target
}

/// Records every tree the real backend returns.
struct RecordingAx {
    inner: Box<dyn Accessibility>,
    trees: Rc<RefCell<Vec<Vec<AxNode>>>>,
    reads: Rc<RefCell<Vec<TargetBinding>>>,
}

impl Accessibility for RecordingAx {
    fn watch(&mut self, takeover: bool) {
        self.inner.watch(takeover);
    }
    fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        self.reads.borrow_mut().push(target);
        let t = self.inner.tree(target, region, frame)?;
        self.trees.borrow_mut().push(t.clone());
        Ok(t)
    }
    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        self.inner.act(target, element, action)
    }
}

/// Owner, width and height of one captured frame.
type FrameRecord = (Option<TargetBinding>, u32, u32);

/// Records the owner and size of every frame.
struct RecordingCapture {
    inner: Box<dyn Capture>,
    frames: Rc<RefCell<Vec<FrameRecord>>>,
}

impl Capture for RecordingCapture {
    fn displays(&self) -> Vec<DisplayInfo> {
        self.inner.displays()
    }
    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        self.inner.display_bounds(display)
    }
    fn windows(&self) -> Vec<WindowInfo> {
        self.inner.windows()
    }
    fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        let f = self.inner.grab(display, plan)?;
        assert_eq!(&f.jpeg[..2], &[0xFF, 0xD8], "a JPEG");
        self.frames.borrow_mut().push((f.owner, f.width, f.height));
        Ok(f)
    }
}

fn values(nodes: &[AxNode], out: &mut Vec<String>) {
    for n in nodes {
        out.extend(n.value.clone());
        out.extend(n.title.clone());
        out.extend(n.label.clone());
        values(&n.children, out);
    }
}

#[test]
fn private_background_session_types_and_presses_through_ui_automation() {
    if !enabled() {
        return;
    }
    let script = repo().join(".scratch").join("windows-e2e-script.txt");
    std::fs::create_dir_all(script.parent().unwrap()).unwrap();
    std::fs::write(&script, "done \"nothing yet\"\n").unwrap();
    let (_brain, url) = brain(&script);
    win::init().unwrap();
    let fx = fixture();

    let target = bound(&fx);

    // A Background session: focus-stealing UIA actions are refused (#747);
    // typing (SetValue) and pressing (Invoke) still run.
    let mut b = win::backends(Some(target), true).unwrap();
    let trees = Rc::new(RefCell::new(Vec::new()));
    let reads = Rc::new(RefCell::new(Vec::new()));
    let frames = Rc::new(RefCell::new(Vec::new()));
    b.ax = Box::new(RecordingAx {
        inner: b.ax,
        trees: trees.clone(),
        reads: reads.clone(),
    });
    b.capture = Box::new(RecordingCapture {
        inner: b.capture,
        frames: frames.clone(),
    });

    let mut cfg = ClientConfig::new(CLIENT_NAME);
    cfg.mode = Mode::Background;
    cfg.scope = CaptureScope::Private {
        display: 1,
        binding: target,
        name: "freefall-fixture".into(),
    };
    assert_eq!(cfg.platform.as_deref(), Some("windows"));
    let t = WsTransport::connect(&url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(cfg, t, b);
    c.start(Duration::from_secs(10)).unwrap();
    assert!(c.capture_once().unwrap(), "first Private-mode frame: {:?}", c.log);

    // Number the elements exactly as the client did, then script the planner.
    let (owner, w, h) = *frames.borrow().last().unwrap();
    assert_eq!(owner, Some(target), "Private-mode frames come from the target only");
    let tree = trees.borrow().last().unwrap().clone();
    let (table, _) = privacy::element_table(&tree, target, [w, h]);
    let field = table
        .iter()
        .find(|e| e.role == "field")
        .unwrap_or_else(|| panic!("no field in {table:?}"));
    let button = table
        .iter()
        .find(|e| e.title.as_deref() == Some("Press me"))
        .unwrap_or_else(|| panic!("no button in {table:?}"));
    assert_eq!(
        table.iter().filter(|e| e.role == "field").count(),
        1,
        "the password field is never listed: {table:?}"
    );
    std::fs::write(
        &script,
        format!(
            "type #{} \"hello from freefall\"\npress #{}\ndone \"typed and pressed\"\n",
            field.n.unwrap(),
            button.n.unwrap()
        ),
    )
    .unwrap();

    c.send_text("fill in the name and press the button").unwrap();
    let deadline = Instant::now() + Duration::from_secs(40);
    let mut last = Instant::now();
    loop {
        assert!(
            Instant::now() < deadline,
            "task did not finish: {:?} {:?}",
            c.results,
            c.log
        );
        if let Some(BrainEvent::TaskUpdated(t)) = c.pump(Duration::from_millis(100)).unwrap()
            && t.state == "done"
        {
            break;
        }
        if last.elapsed() > Duration::from_millis(500) {
            c.capture_once().unwrap();
            last = Instant::now();
        }
    }
    let via: Vec<String> = c
        .results
        .iter()
        .map(|r| r.observed.as_ref().map(|o| o["via"].to_string()).unwrap_or_default())
        .collect();
    assert!(c.results.iter().all(|r| r.ok), "{:?}", c.results);
    assert!(via.iter().any(|v| v.contains("ax-value")), "{via:?}");
    assert!(via.iter().any(|v| v.contains("ax-press")), "{via:?}");
    let pressed = fx
        .out
        .recv_timeout(Duration::from_secs(5))
        .expect("the fixture saw no press");
    assert_eq!(pressed, "pressed name=hello from freefall");

    // Privacy: the secret never left the client, nothing else was read.
    let mut seen = Vec::new();
    for t in trees.borrow().iter() {
        values(t, &mut seen);
    }
    assert!(
        !seen.iter().any(|v| v.contains(SECRET)),
        "the password field was read: {seen:?}"
    );
    assert!(reads.borrow().iter().all(|r| *r == target));
    assert!(frames.borrow().iter().all(|(o, _, _)| *o == Some(target)));
}

#[test]
fn an_open_modal_dialog_is_listed_first_and_marked() {
    use windows::Win32::UI::WindowsAndMessaging::{
        CreateWindowExW, MB_YESNO, MessageBoxW, WINDOW_EX_STYLE, WS_BORDER, WS_CHILD, WS_POPUP, WS_VISIBLE,
    };
    use windows::core::w;
    if !isolated_window_test("an_open_modal_dialog_is_listed_first_and_marked") {
        return;
    }
    win::init().unwrap();
    // A window of this process with a "Yes" button, and a modal message box
    // it owns over it, whose own button is "Yes" too: on a UI thread of
    // their own, which MessageBoxW keeps pumping while the box is open.
    let (owner_tx, owner_rx) = channel();
    let modal = std::thread::spawn(move || {
        // SAFETY: plain Win32 windows of this thread; MessageBoxW runs their message loop.
        unsafe {
            let window = CreateWindowExW(
                WINDOW_EX_STYLE(0),
                w!("STATIC"),
                w!("Freefall modal e2e"),
                WS_POPUP | WS_BORDER | WS_VISIBLE,
                140,
                140,
                640,
                420,
                None,
                None,
                None,
                None,
            )
            .expect("window");
            CreateWindowExW(
                WINDOW_EX_STYLE(0),
                w!("BUTTON"),
                w!("Yes"),
                WS_CHILD | WS_VISIBLE,
                20,
                20,
                120,
                32,
                Some(window),
                None,
                None,
                None,
            )
            .expect("button");
            owner_tx.send(window.0 as isize).unwrap();
            MessageBoxW(Some(window), w!("Save changes?"), w!("Freefall modal e2e"), MB_YESNO);
        }
    });
    let pid = std::process::id();
    let target = TargetBinding {
        pid,
        start_time: win::probe::start_time(pid).unwrap(),
    };
    let mut b = win::backends(Some(target), true).unwrap();
    let scope = CaptureScope::Private {
        display: 1,
        binding: target,
        name: "e2e_windows".into(),
    };
    // Windows localizes MessageBoxW. IDYES is 6 regardless of display language.
    let affirmative = |e: &AxElement| e.role == "button" &&
        (e.id.as_deref() == Some("6") || matches!(e.title.as_deref(), Some("Yes" | "是(Y)" | "是")));
    // Read as the client does each frame, until the box is up.
    let deadline = Instant::now() + Duration::from_secs(15);
    let (table, roots) = loop {
        let bounds = b.capture.display_bounds(1).unwrap();
        if let Ok(plan) = privacy::plan_capture(&scope, bounds, &b.capture.windows()) {
            let frame = [plan.region[2].round() as u32, plan.region[3].round() as u32];
            let tree = b.ax.tree(target, plan.region, frame).unwrap();
            let (table, _) = privacy::element_table(&tree, target, frame);
            let both = table.iter().any(|e| e.layer.as_deref() == Some("dialog") && affirmative(e))
                && table.iter().any(|e| e.layer.is_none() && e.title.as_deref() == Some("Yes"));
            if both || Instant::now() > deadline {
                break (table, tree.len());
            }
        }
        assert!(Instant::now() < deadline, "no window of this process to read");
        std::thread::sleep(Duration::from_millis(200));
    };
    let rows: Vec<_> = table
        .iter()
        .map(|e| (e.role.as_str(), e.title.as_deref(), e.enabled, e.layer.as_deref()))
        .collect();
    // Evidence for the log: how many top-level windows UI Automation gave,
    // and what each row says (is the covered button reported enabled?).
    eprintln!("modal e2e: {roots} top-level windows read; table {rows:?}");
    // Only dismiss our own synthetic dialog so later tests see a clean desktop.
    let owner = win::probe::hwnd(owner_rx.recv_timeout(Duration::from_secs(2)).unwrap());
    unsafe {
        use windows::Win32::UI::WindowsAndMessaging::{GetLastActivePopup, PostMessageW, WM_COMMAND};
        use windows::Win32::Foundation::{LPARAM, WPARAM};
        let popup = GetLastActivePopup(owner);
        assert_ne!(popup, owner);
        assert_eq!(win::probe::pid_of(popup), pid);
        PostMessageW(Some(popup), WM_COMMAND, WPARAM(7), LPARAM(0)).unwrap();
    }
    modal.join().unwrap();
    let first_plain = table.iter().position(|e| e.layer.is_none()).unwrap_or(table.len());
    assert!(first_plain > 0, "nothing marked as in the open dialog: {rows:?}");
    assert!(
        table[..first_plain]
            .iter()
            .all(|e| e.layer.as_deref() == Some("dialog")),
        "{rows:?}"
    );
    let yes = |e: &&AxElement| e.role == "button" && e.title.as_deref() == Some("Yes");
    assert!(
        table[..first_plain].iter().any(affirmative),
        "the box's own Yes: {rows:?}"
    );
    assert!(
        table[first_plain..].iter().any(|e| yes(&e)),
        "the covered Yes behind it is still listed, after it: {rows:?}"
    );
}

#[test]
fn an_open_popup_menu_is_listed_first_and_marked() {
    use windows::Win32::UI::WindowsAndMessaging::{
        AppendMenuW, CreateMenu, CreatePopupMenu, CreateWindowExW, MF_POPUP, MF_STRING, SetForegroundWindow, SetMenu,
        TPM_RETURNCMD, TrackPopupMenu, WINDOW_EX_STYLE, WS_CHILD, WS_OVERLAPPEDWINDOW, WS_VISIBLE,
    };
    use windows::core::w;
    if !isolated_window_test("an_open_popup_menu_is_listed_first_and_marked") {
        return;
    }
    win::init().unwrap();
    // A window of this process with a "Copy" button and a menu bar (its
    // "Edit" menu closed), and a context menu with "Copy" and "Paste" open
    // over it: on a UI thread of their own, which TrackPopupMenu keeps
    // pumping while the menu is open.
    let (menu_tx, menu_rx) = channel();
    let menu_thread = std::thread::spawn(move || {
        // SAFETY: plain Win32 windows and menus of this thread; TrackPopupMenu runs their message loop.
        unsafe {
            let window = CreateWindowExW(
                WINDOW_EX_STYLE(0),
                w!("STATIC"),
                w!("Freefall menu e2e"),
                WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                140,
                140,
                640,
                420,
                None,
                None,
                None,
                None,
            )
            .expect("window");
            CreateWindowExW(
                WINDOW_EX_STYLE(0),
                w!("BUTTON"),
                w!("Copy"),
                WS_CHILD | WS_VISIBLE,
                20,
                20,
                120,
                32,
                Some(window),
                None,
                None,
                None,
            )
            .expect("button");
            let edit = CreatePopupMenu().expect("edit menu");
            AppendMenuW(edit, MF_STRING, 1, w!("Copy")).expect("edit item");
            let bar = CreateMenu().expect("menu bar");
            AppendMenuW(bar, MF_POPUP, edit.0 as usize, w!("Edit")).expect("bar item");
            SetMenu(window, Some(bar)).expect("menu bar set");
            let context = CreatePopupMenu().expect("context menu");
            AppendMenuW(context, MF_STRING, 2, w!("Copy")).expect("context item");
            AppendMenuW(context, MF_STRING, 3, w!("Paste")).expect("context item");
            let _ = SetForegroundWindow(window);
            menu_tx.send(window.0 as isize).unwrap();
            let _ = TrackPopupMenu(context, TPM_RETURNCMD, 400, 300, None, window, None);
            let _ = windows::Win32::UI::WindowsAndMessaging::DestroyMenu(context);
        }
    });
    let pid = std::process::id();
    let target = TargetBinding {
        pid,
        start_time: win::probe::start_time(pid).unwrap(),
    };
    let mut b = win::backends(Some(target), true).unwrap();
    let scope = CaptureScope::Private {
        display: 1,
        binding: target,
        name: "e2e_windows".into(),
    };
    // Read as the client does each frame, until the menu is up.
    let deadline = Instant::now() + Duration::from_secs(15);
    let (table, roots) = loop {
        let bounds = b.capture.display_bounds(1).unwrap();
        if let Ok(plan) = privacy::plan_capture(&scope, bounds, &b.capture.windows()) {
            let frame = [plan.region[2].round() as u32, plan.region[3].round() as u32];
            let tree = b.ax.tree(target, plan.region, frame).unwrap();
            let (table, _) = privacy::element_table(&tree, target, frame);
            let open = table.iter().any(|e| e.title.as_deref() == Some("Paste"));
            if open || Instant::now() > deadline {
                break (table, tree.len());
            }
        }
        assert!(Instant::now() < deadline, "no window of this process to read");
        std::thread::sleep(Duration::from_millis(200));
    };
    let rows: Vec<_> = table
        .iter()
        .map(|e| (e.role.as_str(), e.title.as_deref(), e.layer.as_deref()))
        .collect();
    eprintln!("menu e2e: {roots} top-level windows read; table {rows:?}");
    // Release this fixture's modal menu loop before reading another window in this process.
    let owner = win::probe::hwnd(menu_rx.recv_timeout(Duration::from_secs(2)).unwrap());
    if !menu_thread.is_finished() && win::probe::pid_of(owner) == pid {
        use windows::Win32::Foundation::{LPARAM, WPARAM};
        use windows::Win32::UI::WindowsAndMessaging::{PostMessageW, WM_CANCELMODE};
        // SAFETY: handle from the test UI thread above. No input sent to the desktop.
        unsafe { PostMessageW(Some(owner), WM_CANCELMODE, WPARAM(0), LPARAM(0)).unwrap() };
    }
    let deadline = Instant::now() + Duration::from_secs(3);
    while !menu_thread.is_finished() && Instant::now() < deadline {
        std::thread::sleep(Duration::from_millis(20));
    }
    assert!(menu_thread.is_finished(), "test menu did not close");
    menu_thread.join().unwrap();
    let first_plain = table.iter().position(|e| e.layer.is_none()).unwrap_or(table.len());
    let open = &rows[..first_plain];
    assert!(
        open.iter().all(|(_, _, l)| *l == Some("menu")),
        "only the open menu is marked: {rows:?}"
    );
    for name in ["Copy", "Paste"] {
        assert!(
            open.contains(&("menuitem", Some(name), Some("menu"))),
            "the open menu's {name}, first: {rows:?}"
        );
    }
    let behind = &rows[first_plain..];
    assert!(
        behind.contains(&("button", Some("Copy"), None)),
        "the covered Copy is still listed, after it: {rows:?}"
    );
    assert!(
        behind.contains(&("menuitem", Some("Edit"), None)),
        "the menu bar is not an open menu: {rows:?}"
    );
}

#[test]
fn full_screen_capture_sends_the_primary_display() {
    if !enabled() {
        return;
    }
    // Each step is logged first, so a crash in native code names its call.
    eprintln!("capture e2e: backends");
    win::init().unwrap();
    let mut b = win::backends(None, false).unwrap();
    let bounds = b.capture.display_bounds(1).unwrap();
    eprintln!("capture e2e: display 1 is {bounds:?}, grabbing");
    let plan = privacy::plan_capture(&CaptureScope::FullScreen { display: 1 }, bounds, &[]).unwrap();
    let f = b.capture.grab(1, &plan).unwrap();
    eprintln!("capture e2e: frame {}x{}", f.width, f.height);
    assert_eq!(&f.jpeg[..2], &[0xFF, 0xD8]);
    assert_eq!(f.owner, None);
    assert!(f.width as f64 <= bounds[2] && f.width <= 1920 && f.height > 0);
}

/// Esc down and up, marked as the agent's own with `EXTRA_INFO`, as the user's with 0.
fn esc(extra: usize) {
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        INPUT, INPUT_0, INPUT_KEYBOARD, KEYBD_EVENT_FLAGS, KEYBDINPUT, KEYEVENTF_KEYUP, SendInput, VK_ESCAPE,
    };
    let key = |flags| INPUT {
        r#type: INPUT_KEYBOARD,
        Anonymous: INPUT_0 {
            ki: KEYBDINPUT {
                wVk: VK_ESCAPE,
                wScan: 0,
                dwFlags: flags,
                time: 0,
                dwExtraInfo: extra,
            },
        },
    };
    let inputs = [key(KEYBD_EVENT_FLAGS(0)), key(KEYEVENTF_KEYUP)];
    // SAFETY: two initialized keyboard records.
    unsafe { SendInput(&inputs, size_of::<INPUT>() as i32) };
    std::thread::sleep(Duration::from_millis(50));
}

#[test]
fn the_hooks_see_the_users_escape_twice_and_ignore_the_agents() {
    if !enabled() {
        return;
    }
    let monitor = win::monitor::Monitor::start().unwrap();
    // The agent's own Esc (tagged) twice: ignored.
    esc(freefall_windows::keys::EXTRA_INFO);
    esc(freefall_windows::keys::EXTRA_INFO);
    std::thread::sleep(Duration::from_millis(200));
    let mut a = InputArbiter::new();
    let decisions: Vec<Decision> = monitor.drain().into_iter().map(|e| a.observe(e, true)).collect();
    assert!(!decisions.is_empty(), "the hooks saw nothing");
    assert!(decisions.iter().all(|d| *d == Decision::Ignore), "{decisions:?}");
    // The same keys untagged (as if the user pressed them): Esc twice stops everything.
    esc(0);
    esc(0);
    std::thread::sleep(Duration::from_millis(200));
    let decisions: Vec<Decision> = monitor.drain().into_iter().map(|e| a.observe(e, true)).collect();
    assert!(decisions.contains(&Decision::KillAll), "{decisions:?}");
}

/// Drive mode is not reachable from the binary yet (runner.rs refuses it);
/// this drives the real input backend directly on the runner's desktop.
#[test]
fn drive_holds_are_tracked_released_and_kept_on_the_target() {
    if !enabled() {
        return;
    }
    use freefall_client_core::plan::PlannedEvent;
    use windows::Win32::UI::Input::KeyboardAndMouse::GetAsyncKeyState;
    win::init().unwrap();
    let fx = fixture();
    let target = bound(&fx);
    let mut b = win::backends(Some(target), false).unwrap();
    // SAFETY: reads key state only.
    let lshift_down = || unsafe { GetAsyncKeyState(0xA0) } < 0;

    // Full screen drive: hold shift, then a second post is not blocked by
    // the agent's own shift (the modifier guard leaves it out).
    let hold = [PlannedEvent::KeyDown { key: "shift".into() }];
    assert_eq!(b.input.post(&hold, Mode::Drive, None).unwrap(), "hid-events");
    assert!(lshift_down());
    assert_eq!(b.input.held(), ["shift"]);
    assert!(
        b.input
            .post(&[PlannedEvent::Sleep { ms: 1 }], Mode::Drive, None)
            .is_ok(),
        "own hold is not the user's"
    );
    // Esc twice, takeover and exit all go through release_all.
    assert_eq!(b.input.release_all().unwrap(), ["shift"]);
    assert!(!lshift_down(), "shift is up again");
    assert!(b.input.held().is_empty());

    // Private mode drive: a point far outside the fixture's window is refused
    // before anything is sent (the fixture sits at 120,120, 440x200).
    let away = [
        PlannedEvent::MouseMove { x: 5.0, y: 5.0 },
        PlannedEvent::MouseDown {
            button: freefall_client_core::lines::Button::Left,
        },
    ];
    assert!(
        b.input
            .post(&away, Mode::Drive, Some(target))
            .unwrap_err()
            .contains("off_target_window")
    );
    assert!(b.input.held().is_empty(), "nothing went down");
}

/// A program that really stops responding while its controls are read: Esc
/// twice ends the wait at once, not when UI Automation gives up.
#[test]
fn escape_twice_ends_the_wait_for_an_app_that_hangs() {
    if !enabled() {
        return;
    }
    use freefall_client_core::offthread::INTERRUPTED;
    win::init().unwrap();
    let mut fx = fixture();
    let target = bound(&fx);
    let mut b = win::backends(Some(target), false).unwrap();
    let _monitor = win::monitor::Monitor::start().unwrap();
    let mut read = || b.ax.tree(target, [120.0, 120.0, 440.0, 200.0], [440, 200]);
    assert!(!read().unwrap().is_empty(), "it answers at first");

    writeln!(fx._proc.0.stdin.as_mut().unwrap(), "hang").unwrap();
    assert_eq!(fx.out.recv_timeout(Duration::from_secs(5)).unwrap(), "hanging");
    let hung = Instant::now();
    let user = std::thread::spawn(|| {
        std::thread::sleep(Duration::from_secs(1));
        esc(0);
        esc(0);
        Instant::now()
    });
    while read() != Err(INTERRUPTED.into()) {
        assert!(hung.elapsed() < Duration::from_secs(10), "no stop");
    }
    let stopped = Instant::now();
    let late = stopped.saturating_duration_since(user.join().unwrap());
    eprintln!("stopped {late:?} after Esc twice");
    assert!(late < Duration::from_secs(1), "{late:?}");
}

#[test]
fn rows_scrolled_out_of_view_are_not_read() {
    use windows::Win32::Foundation::{LPARAM, WPARAM};
    use windows::Win32::UI::WindowsAndMessaging::{
        CreateWindowExW, DispatchMessageW, GetMessageW, LB_ADDSTRING, LB_GETTOPINDEX, LB_SETTOPINDEX, MSG,
        SendMessageW, WINDOW_EX_STYLE, WINDOW_STYLE, WS_BORDER, WS_CHILD, WS_POPUP, WS_VISIBLE, WS_VSCROLL,
    };
    use windows::core::{HSTRING, PCWSTR, w};
    if !isolated_window_test("rows_scrolled_out_of_view_are_not_read") {
        return;
    }
    win::init().unwrap();
    // A window of this process: an "Above" button, a short list whose rows
    // scrolled out above it sit over that button, a long list (more rows
    // than the read's node budget), and an "After" button after both. Both
    // lists are scrolled to their end. On a UI thread of their own.
    let (tx, rx) = channel();
    std::thread::spawn(move || {
        // SAFETY: plain Win32 windows of this thread, and its message loop.
        unsafe {
            let window = CreateWindowExW(
                WINDOW_EX_STYLE(0),
                w!("STATIC"),
                w!("Freefall offscreen e2e"),
                WS_POPUP | WS_BORDER | WS_VISIBLE,
                140,
                140,
                640,
                420,
                None,
                None,
                None,
                None,
            )
            .expect("window");
            let child = |class: PCWSTR, text: PCWSTR, x, y, style: WINDOW_STYLE| {
                CreateWindowExW(
                    WINDOW_EX_STYLE(0),
                    class,
                    text,
                    WS_CHILD | WS_VISIBLE | style,
                    x,
                    y,
                    200,
                    if style.contains(WS_VSCROLL) { 120 } else { 32 },
                    Some(window),
                    None,
                    None,
                    None,
                )
                .expect("child")
            };
            child(w!("BUTTON"), w!("Above"), 20, 20, WINDOW_STYLE(0));
            let short = child(w!("LISTBOX"), w!("Short"), 20, 160, WS_VSCROLL | WS_BORDER);
            let long = child(w!("LISTBOX"), w!("Long"), 260, 160, WS_VSCROLL | WS_BORDER);
            child(w!("BUTTON"), w!("After"), 20, 330, WINDOW_STYLE(0));
            // Unsorted (no LBS_SORT): row i is "{name} {i}". Returns the top row once scrolled to the end.
            let fill = |list, name: &str, rows: usize| {
                for i in 0..rows {
                    let text = HSTRING::from(format!("{name} {i}"));
                    SendMessageW(list, LB_ADDSTRING, None, Some(LPARAM(text.as_ptr() as isize)));
                }
                SendMessageW(list, LB_SETTOPINDEX, Some(WPARAM(rows - 1)), None);
                SendMessageW(list, LB_GETTOPINDEX, None, None).0 as usize
            };
            let tops = (fill(short, "Short", 40), fill(long, "Long", 4000));
            tx.send(tops).unwrap();
            let mut msg = MSG::default();
            while GetMessageW(&mut msg, None, 0, 0).as_bool() {
                DispatchMessageW(&msg);
            }
        }
    });
    let (short_top, long_top) = rx.recv_timeout(Duration::from_secs(30)).expect("the window is up");
    let pid = std::process::id();
    let target = TargetBinding {
        pid,
        start_time: win::probe::start_time(pid).unwrap(),
    };
    let mut b = win::backends(Some(target), true).unwrap();
    let scope = CaptureScope::Private {
        display: 1,
        binding: target,
        name: "e2e_windows".into(),
    };
    fn count(n: &AxNode) -> usize {
        1 + n.children.iter().map(count).sum::<usize>()
    }
    // Read as the client does each frame, until "After" is listed.
    let deadline = Instant::now() + Duration::from_secs(15);
    let (table, nodes) = loop {
        let bounds = b.capture.display_bounds(1).unwrap();
        if let Ok(plan) = privacy::plan_capture(&scope, bounds, &b.capture.windows()) {
            let frame = [plan.region[2].round() as u32, plan.region[3].round() as u32];
            let tree = b.ax.tree(target, plan.region, frame).unwrap();
            let (table, _) = privacy::element_table(&tree, target, frame);
            let after = table.iter().any(|e| e.title.as_deref() == Some("After"));
            if after || Instant::now() > deadline {
                break (table, tree.iter().map(count).sum::<usize>());
            }
        }
        assert!(Instant::now() < deadline, "no window of this process to read");
        std::thread::sleep(Duration::from_millis(200));
    };
    let titles: Vec<_> = table.iter().filter_map(|e| e.title.as_deref()).collect();
    // Evidence for the log: how much was read, and what is listed.
    eprintln!("offscreen e2e: tops Short {short_top} Long {long_top}; {nodes} nodes read; table {titles:?}");
    assert!(
        short_top > 0 && long_top > 3000,
        "both lists scrolled: {short_top} {long_top}"
    );
    let row = |name: &str, t: &str| t.strip_prefix(name).and_then(|i| i.trim().parse::<usize>().ok());
    for title in ["Above", "After", "Short 39", "Long 3999"] {
        assert!(titles.contains(&title), "{title} is on screen and listed: {titles:?}");
    }
    let hidden: Vec<_> = titles
        .iter()
        .filter(|t| row("Short", t).is_some_and(|i| i < short_top) || row("Long", t).is_some_and(|i| i < long_top))
        .collect();
    assert!(
        hidden.is_empty(),
        "rows scrolled out above their list are not listed: {hidden:?}"
    );
    assert!(
        nodes < 3000,
        "the scrolled-out rows used none of the read: {nodes} nodes"
    );
}
