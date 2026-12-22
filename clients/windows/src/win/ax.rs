//! UI Automation on the bound target only: ElementFromHandleBuildCache on each
//! of the target's top-level windows with one cache request (control view,
//! subtree), then `uia::to_ax`. Field values are read afterwards for plain
//! text fields only; a password field, and anything under one, is never read.
//! What is scrolled or collapsed out of view is not kept (`uia::read_subtree`).
//!
//! A Store app is read from its CoreWindow (winlist::owner), never from the
//! frame host that draws every Store app.
//!
//! Acting never touches the pointer: InvokePattern, TogglePattern,
//! SelectionItemPattern, ExpandCollapsePattern, ValuePattern.SetValue and
//! SetFocus on the element the session picked from the table, and as the last
//! press choice LegacyIAccessible DoDefaultAction (classic Win32 controls with
//! none of those patterns). One action is chosen in `uia::plan_act`; never a
//! password field.

use std::time::{Duration, Instant};
use windows::Win32::UI::Accessibility::{IUIAutomationTreeWalker, TreeScope_Element};
use freefall_client_core::backend::{Accessibility, AxAction, Focus};
use freefall_client_core::offthread::{LIMIT, NOT_ANSWERING, Permit};
use freefall_client_core::privacy::{AxNode, TargetBinding};
use freefall_client_core::protocol::AxElement;
use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, CoCreateInstance};
use windows::Win32::UI::Accessibility::{
    CUIAutomation8, IUIAutomation, IUIAutomation2, IUIAutomationCacheRequest, IUIAutomationElement,
    IUIAutomationExpandCollapsePattern, IUIAutomationInvokePattern, IUIAutomationLegacyIAccessiblePattern,
    IUIAutomationSelectionItemPattern, IUIAutomationTogglePattern, IUIAutomationValuePattern, TreeScope_Subtree,
    UIA_AutomationIdPropertyId, UIA_BoundingRectanglePropertyId, UIA_ClassNamePropertyId, UIA_ControlTypePropertyId,
    UIA_E_TIMEOUT, UIA_ExpandCollapsePatternId, UIA_HelpTextPropertyId, UIA_InvokePatternId, UIA_IsDialogPropertyId,
    UIA_IsEnabledPropertyId, UIA_IsPasswordPropertyId, UIA_LegacyIAccessiblePatternId, UIA_NamePropertyId,
    UIA_PROPERTY_ID, UIA_ProcessIdPropertyId, UIA_SelectionItemPatternId, UIA_TogglePatternId, UIA_ValuePatternId,
    UIA_WindowIsModalPropertyId,
};
use windows::Win32::UI::WindowsAndMessaging::IsHungAppWindow;
use windows::core::{BSTR, Interface};
use windows::Win32::UI::WindowsAndMessaging::{GW_OWNER,GetWindow};
use windows::Win32::UI::Accessibility::UIA_IsOffscreenPropertyId;

use super::probe;
use windows::Win32::System::Variant::VARIANT;
use windows::Win32::UI::Accessibility::TreeScope_Descendants;
use crate::uia::{self, FocusNode, Patterns, UiaAct, UiaElement, property};
use crate::winlist;

// The pure module's ids are the SDK's: checked when this compiles for Windows.
const _: () = {
    assert!(UIA_BoundingRectanglePropertyId.0 == property::BOUNDING_RECTANGLE);
    assert!(UIA_ProcessIdPropertyId.0 == property::PROCESS_ID);
    assert!(UIA_ControlTypePropertyId.0 == property::CONTROL_TYPE);
    assert!(UIA_NamePropertyId.0 == property::NAME);
    assert!(UIA_IsEnabledPropertyId.0 == property::IS_ENABLED);
    assert!(UIA_AutomationIdPropertyId.0 == property::AUTOMATION_ID);
    assert!(UIA_HelpTextPropertyId.0 == property::HELP_TEXT);
    assert!(UIA_IsPasswordPropertyId.0 == property::IS_PASSWORD);
    assert!(UIA_ClassNamePropertyId.0 == property::CLASS_NAME);
    assert!(UIA_WindowIsModalPropertyId.0 == property::WINDOW_IS_MODAL);
    assert!(UIA_IsDialogPropertyId.0 == property::IS_DIALOG);
    assert!(UIA_IsOffscreenPropertyId.0 == property::IS_OFFSCREEN);
};

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("uia: {what}: {e}")
}

/// A cached boolean property; false when it is not cached, not supported or
/// not a boolean.
unsafe fn cached_bool(e: &IUIAutomationElement, id: i32) -> bool {
    // SAFETY: a cached read on an element from this thread's UIA client.
    unsafe { e.GetCachedPropertyValue(UIA_PROPERTY_ID(id)) }
        .ok()
        .and_then(|v| bool::try_from(&v).ok())
        .unwrap_or(false)
}
/// A cached element of the target, as `uia::read_subtree` walks it.
// The normal path keeps the fast cached tree. A slow provider switches
// to a time-limited walk on the next read, without touching editor scope.
struct Walk {
    partial: std::cell::Cell<bool>,
    walker: IUIAutomationTreeWalker,
    cache: IUIAutomationCacheRequest,
    deadline: Instant,
    permit: Permit,
}

struct CachedElement<'a>(IUIAutomationElement, Option<&'a Walk>);

impl uia::Cached for CachedElement<'_> {
    fn is_offscreen(&self) -> Option<bool> {
        // SAFETY: a cached read on an element from this thread's UIA client.
        unsafe { self.0.CachedIsOffscreen() }.ok().map(|b| b.as_bool())
    }

    fn is_password(&self) -> bool {
        // SAFETY: as above.
        unsafe { self.0.CachedIsPassword() }
            .map(|b| b.as_bool())
            .unwrap_or(true) // unknown: treat as secret
    }

    fn rect(&self) -> [i64; 4] {
        // SAFETY: as above.
        let r = unsafe { self.0.CachedBoundingRectangle() }.unwrap_or_default();
        [
            r.left as i64,
            r.top as i64,
            (r.right - r.left) as i64,
            (r.bottom - r.top) as i64,
        ]
    }

    fn children(&self) -> impl Iterator<Item = Self> {
        // SAFETY: COM objects stay on the same UIA worker and are read-only.
        let list = if self.1.is_none() { unsafe { self.0.GetCachedChildren() }.ok() } else { None };
        let n = list.as_ref().and_then(|l| unsafe { l.Length() }.ok()).unwrap_or(0);
        let mut previous: Option<IUIAutomationElement> = None;
        let count = if self.1.is_some() { 60 } else { n };
        (0..count).map_while(move |i| {
            let Some(w) = self.1 else {
                return unsafe { list.as_ref()?.GetElement(i) }.ok().map(|e| CachedElement(e, None));
            };
            if Instant::now() >= w.deadline || w.permit.wanted().is_err() { w.partial.set(true); return None; }
            let next = unsafe {
                match previous.as_ref() {
                    Some(e) => w.walker.GetNextSiblingElementBuildCache(e, &w.cache),
                    None => w.walker.GetFirstChildElementBuildCache(&self.0, &w.cache),
                }
            }.ok()?;
            if i + 1 == count { w.partial.set(true); }
            previous = Some(next.clone());
            Some(CachedElement(next, Some(w)))
        })
    }
}

/// A cached property of a pattern; None when the element does not have it.
/// Without the flag Windows answers with a default, which reads as "off".
unsafe fn cached_state<T: for<'a> TryFrom<&'a windows::Win32::System::Variant::VARIANT>>(
    e: &IUIAutomationElement,
    id: i32,
) -> Option<T> {
    // SAFETY: a cached read on an element from this thread's UIA client.
    unsafe { e.GetCachedPropertyValueEx(UIA_PROPERTY_ID(id), true) }
        .ok()
        .and_then(|v| T::try_from(&v).ok())
}
/// Bound confirmation time for a posted Windows Forms click.
const CLICK_WAIT: std::time::Duration = std::time::Duration::from_secs(1);

/// Presses a Windows Forms button with a posted click; None for anything else.
/// Such a button answers UI Automation only when its click code is over. If that
/// shows a dialog, the call waits for the dialog to close and UI Automation reads
/// nothing of the app until then. The same click as a message leaves both free.
/// A button that is off, or behind the dialog of its own window, is left to UI
/// Automation, which refuses it; the message would press it.
/// An error that says "click sent" must not lead to a second press: the brain
/// stops the task at it.
fn click_forms_button(live: &IUIAutomationElement, target: TargetBinding, expected: isize) -> Option<Result<(), String>> {
    use std::time::{Duration, Instant};

    use windows::Win32::Foundation::{LPARAM, WPARAM};
    use windows::Win32::UI::Input::KeyboardAndMouse::IsWindowEnabled;
    use windows::Win32::UI::WindowsAndMessaging::{
        BM_CLICK, GA_ROOT, GetAncestor, GetClassNameW, IsWindow, PostMessageW, SMTO_NORMAL, SendMessageTimeoutW,
        WM_NULL,
    };
    // SAFETY: a property read on a live element, a class name into our buffer,
    // and messages without pointers to the element's own window.
    unsafe {
        let hwnd = live.CurrentNativeWindowHandle().ok().filter(|h| !h.is_invalid())?;
        let root = GetAncestor(hwnd, GA_ROOT);
        if root.0 as isize != expected || probe::owner_of(hwnd).0 != target.pid
            || probe::start_time(target.pid) != Some(target.start_time) {
            return Some(Err("stale_target".into()));
        }
        let mut class = [0u16; 64];
        let n = GetClassNameW(hwnd, &mut class) as usize;
        let class = String::from_utf16_lossy(&class[..n]).to_ascii_lowercase();
        let on = IsWindowEnabled(hwnd).as_bool() && IsWindowEnabled(GetAncestor(hwnd, GA_ROOT)).as_bool();
        if !class.starts_with("windowsforms10.button.") || !on {
            return None;
        }
        if let Err(e) = PostMessageW(Some(hwnd), BM_CLICK, WPARAM(0), LPARAM(0)) {
            return Some(Err(err("act")(e)));
        }
        // Until the app answers again, so the next picture shows what a slow
        // click did; an open dialog answers at once. Twice, because an app that
        // was busy answers the first before it gets to the click. No answer from
        // a button that is gone is fine: the click closed its window.
        let end = Instant::now() + CLICK_WAIT;
        for _ in 0..2 {
            std::thread::sleep(Duration::from_millis(30));
            let left = end.saturating_duration_since(Instant::now()).as_millis() as u32;
            if SendMessageTimeoutW(hwnd, WM_NULL, WPARAM(0), LPARAM(0), SMTO_NORMAL, left.max(1), None).0 == 0 {
                if IsWindow(Some(hwnd)).as_bool() {
                    let s = CLICK_WAIT.as_secs();
                    return Some(Err(format!(
                        "click sent, effect unknown: the app has not answered for {s} seconds"
                    )));
                }
                break;
            }
        }
        Some(Ok(()))
    }
}

fn classic_combo(live:&IUIAutomationElement,target:TargetBinding,before:&str,text:&str)->Result<(),String> {
    use windows::Win32::Foundation::{LPARAM,WPARAM};
    use windows::Win32::UI::Controls::{GetComboBoxInfo,COMBOBOXINFO};
    use windows::Win32::UI::WindowsAndMessaging::{
        GWL_STYLE, GetWindowLongPtrW, GetParent, SendMessageTimeoutW,
        SMTO_ABORTIFHUNG, WM_GETTEXT, WM_GETTEXTLENGTH, IsWindowVisible
    };
    use windows::Win32::UI::Input::KeyboardAndMouse::IsWindowEnabled;
    let suffix=text.strip_prefix(before).ok_or("combo: append only")?;
    // SAFETY: standard marshalled control messages on the unique child of the bound combo.
    unsafe {
        let parent=live.CurrentNativeWindowHandle().map_err(err("combo"))?;
        let mut info=COMBOBOXINFO {cbSize: size_of::<COMBOBOXINFO>() as u32,..Default::default()};
        GetComboBoxInfo(parent,&mut info).map_err(err("combo child"))?;
        let h=info.hwndItem;
        let check=|| !h.is_invalid() && GetParent(h).ok()==Some(parent)
            && probe::owner_of(h).0==target.pid && probe::start_time(target.pid)==Some(target.start_time)
            && probe::within_editor_scope(h,target.pid) && probe::class_name(h).eq_ignore_ascii_case("Edit")
            && GetWindowLongPtrW(h,GWL_STYLE)&0x820==0 && IsWindowEnabled(h).as_bool() && IsWindowVisible(h).as_bool();
        let send=|msg,wp,lp| {
            let mut out=0;
            if !check() || SendMessageTimeoutW(h,msg,WPARAM(wp),LPARAM(lp),SMTO_ABORTIFHUNG,350,Some(&mut out)).0==0 {
                return Err("type_unverified: combo no longer available");
            }
            Ok(out)
        };
        let read=|| -> Result<String,String> {
            let n=send(WM_GETTEXTLENGTH,0,0)?;
            if n>4096 {return Err("combo: oversized value".into());}
            let mut buf=vec![0u16;n+1];
            let len=send(WM_GETTEXT,n+1,buf.as_mut_ptr() as isize)?;
            Ok(String::from_utf16_lossy(&buf[..len.min(n)]))
        };
        if read()?!=before {return Err("stale_target".into());}
        let end=before.encode_utf16().count();
        let units:Vec<_>=suffix.encode_utf16().chain([0]).collect();
        send(0xb1,end,end as isize)?;
        send(0xc2,1,units.as_ptr() as isize)?;
        if read()?!=text {return Err("type_unverified: combo did not accept text".into());}
    }
    Ok(())
}

pub struct WinAx {
    /// Background mode (#747): focus-stealing UIA actions are refused.
    background: bool,
    permit: Permit,
    uia: IUIAutomation,
    cache: IUIAutomationCacheRequest,
    /// Live elements of the last read, indexed by `UiaElement::handle`.
    store: Vec<IUIAutomationElement>,
    last: Vec<UiaElement>,
    bounded: bool,
    partial: bool,
}

impl WinAx {
    pub fn new(background: bool, permit: Permit) -> Result<WinAx, String> {
        // SAFETY: COM is initialized (MTA) by win::init.
        unsafe {
            let uia: IUIAutomation2 =
                CoCreateInstance(&CUIAutomation8, None, CLSCTX_INPROC_SERVER).map_err(err("CUIAutomation8"))?;
            // One question to a program that hangs. The default is 20 s, and
            // until then this thread is of no use to the next session step.
            uia.SetTransactionTimeout(LIMIT.as_millis() as u32)
                .map_err(err("time limit"))?;
            if background {
                uia.SetAutoSetFocus(false).map_err(err("disable UIA auto-focus"))?;
                if uia.AutoSetFocus().map_err(err("read UIA auto-focus"))?.as_bool() {
                    return Err("uia: implicit background focus enabled".into());
                }
            }
            let uia: IUIAutomation = uia.cast().map_err(err("IUIAutomation"))?;
            let cache = uia.CreateCacheRequest().map_err(err("cache request"))?;
            for id in property::CACHED {
                cache.AddProperty(UIA_PROPERTY_ID(id)).map_err(err("cache property"))?;
            }
            for id in property::DIALOG.into_iter().chain(property::STATE) {
                // An older system refuses IsDialog: the others still tell a dialog.
                let _ = cache.AddProperty(UIA_PROPERTY_ID(id));
            }
            cache.SetTreeScope(TreeScope_Subtree).map_err(err("tree scope"))?;
            cache
                .SetTreeFilter(&uia.ControlViewCondition().map_err(err("control view"))?)
                .map_err(err("tree filter"))?;
            Ok(WinAx {
                background,
                permit,
                uia,
                cache,
                store: Vec::new(),
                last: Vec::new(),
                partial: false,
                bounded: std::env::var("FF_UIA_BOUNDED").as_deref() == Ok("1"),
            })
        }
    }

    /// One cached element to the pure struct; its value read only when allowed.
    fn read(&mut self, e: &CachedElement, under_password: bool, top_window:isize) -> UiaElement {
        let (is_password, rect) = (uia::Cached::is_password(e), uia::Cached::rect(e));
        let e = &e.0;
        if self.permit.wanted().is_err() {return UiaElement::default();}
        // SAFETY: cached reads on an element from this thread's UIA client.
        unsafe {
            let control_type = e.CachedControlType().map(|c| c.0).unwrap_or(0); // unknown: "group", never listed as a control
            let mut out = UiaElement {
                handle: self.store.len(),
                control_type,
                name: e.CachedName().map(|s| s.to_string()).unwrap_or_default(),
                automation_id: e.CachedAutomationId().map(|s| s.to_string()).unwrap_or_default(),
                help_text: e.CachedHelpText().map(|s| s.to_string()).unwrap_or_default(),
                is_enabled: e.CachedIsEnabled().map(|b| b.as_bool()).unwrap_or(false),
                is_password,
                process_id: e.CachedProcessId().unwrap_or(0) as u32,
                class_name: e.CachedClassName().map(|s| s.to_string()).unwrap_or_default(),
                is_dialog: cached_bool(e, property::IS_DIALOG),
                is_modal: cached_bool(e, property::WINDOW_IS_MODAL),
                top_window,
                toggle: cached_state(e, property::TOGGLE_STATE),
                selected: cached_state(e, property::IS_SELECTED),

                // Screen rect for now; mapped to frame pixels by `tree`.
                rect,
                ..Default::default()
            };
            self.store.push(e.clone());
            if uia::reads_value(control_type, is_password, under_password)
                && let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                && let Ok(v) = p.CurrentValue()
            {
                out.value = Some(uia::clip_value(&v.to_string()));
            }
            out
        }
    }

    fn check_live(&self, e: &IUIAutomationElement, target: TargetBinding) -> Result<(), String> {
        if probe::start_time(target.pid) != Some(target.start_time) || !probe::editor_valid(target.pid) {
            return Err("editor binding changed".into());
        }
        // SAFETY: read-only identity checks, no cached password decision.
        unsafe {
            if e.CurrentProcessId().ok() != Some(target.pid as i32)
                || !e.CurrentIsPassword().is_ok_and(|v| !v.as_bool()) {
                return Err("stale_target: unable to confirm a non-secret control".into());
            }
        }
        Ok(())
    }

    fn patterns(e: &IUIAutomationElement) -> Patterns {
        // SAFETY: pattern queries on a live element; failures mean "not supported".
        unsafe {
            Patterns {
                invoke: e
                    .GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId)
                    .is_ok(),
                toggle: e
                    .GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId)
                    .is_ok(),
                selection_item: e
                    .GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
                    .is_ok(),
                expand_collapse: e
                    .GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId)
                    .is_ok(),
                value: e
                    .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                    .is_ok(),
                default_action: e
                    .GetCurrentPatternAs::<IUIAutomationLegacyIAccessiblePattern>(UIA_LegacyIAccessiblePatternId)
                    .and_then(|p| p.CurrentDefaultAction())
                    .is_ok_and(|a| !a.is_empty()),
            }
        }
    }
}

fn map_rects(e: &mut UiaElement, region: [f64; 4], frame: [u32; 2]) {
    let r = e.rect;
    e.rect = uia::frame_rect([r[0] as f64, r[1] as f64, r[2] as f64, r[3] as f64], region, frame);
    for c in &mut e.children {
        map_rects(c, region, frame);
    }
}

impl Accessibility for WinAx {
    fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        self.store.clear();
        self.last.clear();
        if probe::start_time(target.pid) != Some(target.start_time) {
            return Err("uia: the target app exited".into());
        }
        // Only the target's own top-level windows: no other process is read.
        // File Explorer's desktop and taskbars are left out (winlist::ax_windows).
        let mut budget = uia::Budget::default();
        let started = Instant::now();
        let walk = if self.bounded {
            // SAFETY: clone the existing cache, retaining the R2 property set.
            unsafe {
                let cache = self.cache.Clone().map_err(err("cache clone"))?;
                cache.SetTreeScope(TreeScope_Element).map_err(err("cache scope"))?;
                Some(Walk {
                    partial: std::cell::Cell::new(false),
                    walker: self.uia.ControlViewWalker().map_err(err("control walker"))?,
                    cache,
                    deadline: started + Duration::from_millis(250),
                    permit: self.permit.clone(),
                })
            }
        } else { None };
        let windows = probe::windows();
        let classes: Vec<(isize, String)> = winlist::paint_order(&windows, target)
            .into_iter()
            .rev()
            .map(|(hwnd, _)| (hwnd, probe::class_name(probe::hwnd(hwnd))))
            .collect();
        let classes: Vec<(isize, &str)> = classes.iter().map(|(h, c)| (*h, c.as_str())).collect();
        for hwnd in winlist::ax_windows(&classes) {
            // A Store app is read from its CoreWindow: the frame around it
            // belongs to the frame host, and to_ax drops other processes' nodes.
            let (pid, root) = probe::owner_of(probe::hwnd(hwnd));
            if pid != target.pid {
                continue; // changed owner between the list and the read
            }
            // Windows already calls it "not responding": do not wait for it.
            // SAFETY: a plain query on a window handle.
            if unsafe { IsHungAppWindow(probe::hwnd(root)) }.as_bool() {
                return Err(NOT_ANSWERING.into());
            }
            for editor in probe::editor_roots(probe::hwnd(root), pid) {
                if probe::owner_of(editor).0 != pid || probe::start_time(pid) != Some(target.start_time) {
                    return Err("uia: editor owner changed".into());
                }
                self.permit.wanted()?;
                if walk.as_ref().is_some_and(|w| Instant::now() >= w.deadline) { break; }
                let request = walk.as_ref().map_or(&self.cache, |w| &w.cache);
                // SAFETY: a window of the target, checked just above.
                let root = match unsafe { self.uia.ElementFromHandleBuildCache(editor, request) } {
                    Ok(r) => r,
                    Err(e) if e.code().0 as u32 == UIA_E_TIMEOUT => { self.bounded = true; return Err(NOT_ANSWERING.into()); },
                    Err(_) => continue, // closed between the list and the read
                };
                self.permit.wanted()?;
                let mut read = |e: &CachedElement, under_password| self.read(e, under_password, hwnd);
                if let Some(mut e) = uia::read_subtree(&CachedElement(root, walk.as_ref()), false, 0, None, &mut budget, &mut read) {
                // For uia::layer: a popup menu is a top-level window of its own,
                // and a dialog of another window has that window as its owner.
                e.top_level = true;
                // SAFETY: a window handle of the target; GetWindow only reads it.
                e.owned = unsafe { GetWindow(probe::hwnd(hwnd), GW_OWNER) }.is_ok_and(|o| !o.is_invalid());
                    self.permit.wanted()?;
                    map_rects(&mut e, region, frame);
                    self.last.push(e);
                }
            }
        }
        self.partial = budget.kept >= uia::MAX_NODES || budget.seen >= uia::MAX_SEEN
            || walk.as_ref().is_some_and(|w| w.partial.get() || Instant::now() >= w.deadline);
        if started.elapsed() > Duration::from_millis(750) || budget.seen >= uia::MAX_SEEN {
            self.bounded = true;
        }
        let start = probe::memo_start_time();
        Ok(self.last.iter().map(|e| uia::to_ax(e, &start)).collect())
    }

    fn partial_tree(&self) -> bool { self.partial }

    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        let start = probe::memo_start_time();
        let found = uia::locate(&self.last, element, &start, target)
            .ok_or("stale_target")?
            .clone();
        let live = self.store.get(found.handle).ok_or("stale_target")?.clone();
        self.check_live(&live, target)?;
        let mut e = found;
        e.patterns = Self::patterns(&live);
        // The current text, to append to (never read for a password field:
        // plan_act refuses those before anything is read or written).
        let current = if matches!(action, AxAction::Insert(_)) && !e.is_password {
            // SAFETY: ValuePattern on a live, non-password element of the target.
            unsafe {
                let p = live
                    .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                    .ok();
                if let Some(p) = &p
                    && p.CurrentIsReadOnly().map(|b| b.as_bool()).unwrap_or(true)
                {
                    return Err("bad_command: the field is read-only".into());
                }
                p.and_then(|p| p.CurrentValue().ok()).map(|v| v.to_string())
            }
        } else {
            None
        };
        if matches!(action, AxAction::Insert(_)) && current.as_deref().map(uia::clip_value) != e.value {
            return Err("stale_target: value changed".into());
        }
        let act = uia::plan_act(&e, action, current.as_deref(), self.background)?;
        // The user may have stopped while the reads above waited for the app.
        self.check_live(&live, target)?;
        // A recycled native element must still belong to the same root.
        if let Ok(h) = unsafe { live.CurrentNativeWindowHandle() } && !h.is_invalid() {
            use windows::Win32::UI::WindowsAndMessaging::{GetAncestor,GA_ROOT};
            if unsafe { GetAncestor(h,GA_ROOT) }.0 as isize != e.top_window
                || probe::owner_of(h).0 != target.pid {
                return Err("stale_target: native root changed".into());
            }
        }
        self.permit.take()?;
        if matches!(act, UiaAct::Invoke | UiaAct::DefaultAction)
            && e.class_name.to_ascii_lowercase().starts_with("windowsforms10.button.")
            && let Some(clicked) = click_forms_button(&live, target, e.top_window) {
            return clicked.map(|()| act.via());
        }
        // #2842. A classic editable combo may silently ignore ValuePattern.
        // Append through the actual Edit so its parent receives CBN_EDITCHANGE.
        // No second delivery on failure. Confirm both child and parent values.
        let mut delivered=false;
        if let UiaAct::SetValue(text) = &act
            && e.control_type == uia::control::COMBO_BOX
            && e.class_name.eq_ignore_ascii_case("combobox") {
            let before=current.as_deref().ok_or("combo: missing value")?;
            classic_combo(&live,target,before,text)?;
            delivered=true;
        }
        // SAFETY: pattern calls on a live element of the bound target.
        unsafe {
            match &act {
                UiaAct::Invoke => live
                    .GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId)
                    .and_then(|p| p.Invoke()),
                UiaAct::Toggle => live
                    .GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId)
                    .and_then(|p| p.Toggle()),
                UiaAct::Select => live
                    .GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
                    .and_then(|p| p.Select()),
                UiaAct::Expand => live
                    .GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId)
                    .and_then(|p| p.Expand()),
                UiaAct::DefaultAction => live
                    .GetCurrentPatternAs::<IUIAutomationLegacyIAccessiblePattern>(UIA_LegacyIAccessiblePatternId)
                    .and_then(|p| p.DoDefaultAction()),
                UiaAct::Focus => live.SetFocus(),
                UiaAct::SetValue(_) if delivered => Ok(()),
                UiaAct::SetValue(v) => live
                    .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                    .and_then(|p| p.SetValue(&BSTR::from(v.as_str()))),
            }
        }
        .map_err(err("act"))?;
        if let UiaAct::SetValue(expected) = &act {
            // A successful SetValue only acknowledges delivery. Poll the original
            // element, never send a second edit, even if the first one was delayed.
            let deadline = Instant::now() + Duration::from_millis(300);
            loop {
                self.check_live(&live, target)?;
                // SAFETY: the bound non-password field was checked immediately above.
                let result = unsafe {
                    live.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                        .and_then(|pattern| pattern.CurrentValue())
                };
                if result.is_ok_and(|v| v.to_string() == *expected) { break; }
                if Instant::now() >= deadline {
                    return Err("type_unverified: inspect field, never replay".into());
                }
                std::thread::sleep(Duration::from_millis(25));
            }
        }
        Ok(act.via())
    }
    fn focus(&mut self, target: TargetBinding) -> Option<Focus> {
        if !probe::editor_valid(target.pid) {return None;}
        if probe::selected_window().is_some() {
            // SAFETY: do not report focus from a sibling in the same process.
            let fg = unsafe { windows::Win32::UI::WindowsAndMessaging::GetForegroundWindow() };
            if !probe::within_editor_scope(fg, target.pid) { return None; }
        }
        if probe::start_time(target.pid) != Some(target.start_time) {
            return None;
        }
        // SAFETY: live reads on elements from this thread's UIA client. Only
        // elements of the target's process are read: the walk up stops at the
        // first element of another process (the desktop, a Store app's frame).
        unsafe {
            let own = |e: &IUIAutomationElement| e.CurrentProcessId().is_ok_and(|p| p as u32 == target.pid);
            let flag = |e: &IUIAutomationElement, id: i32| {
                e.GetCurrentPropertyValue(UIA_PROPERTY_ID(id))
                    .ok()
                    .and_then(|v| bool::try_from(&v).ok())
                    .unwrap_or(false)
            };
            let node = |e: &IUIAutomationElement| FocusNode {
                control_type: e.CurrentControlType().map(|c| c.0).unwrap_or(0),
                name: e.CurrentName().map(|s| s.to_string()).unwrap_or_default(),
                help_text: e.CurrentHelpText().map(|s| s.to_string()).unwrap_or_default(),
                class_name: e.CurrentClassName().map(|s| s.to_string()).unwrap_or_default(),
                is_password: e.CurrentIsPassword().map(|b| b.as_bool()).unwrap_or(true), // unknown: treat as secret
                is_dialog: flag(e, uia::IS_DIALOG),
                has_text_pattern: flag(e, uia::IS_TEXT_PATTERN_AVAILABLE),
            };
            let focused = self.uia.GetFocusedElement().ok()?;
            if !own(&focused) {
                return None;
            }
            let walker = self.uia.ControlViewWalker().ok()?;
            let mut above: Vec<IUIAutomationElement> = Vec::new();
            let mut parent = walker.GetParentElement(&focused).ok();
            while let Some(p) = parent {
                if above.len() >= uia::FOCUS_DEPTH || !own(&p) {
                    break;
                }
                parent = walker.GetParentElement(&p).ok();
                above.push(p);
            }
            let nodes: Vec<FocusNode> = above.iter().map(node).collect();
            // The text in the dialog around it: its text elements, a bounded
            // read, never a password field's.
            let mut texts = Vec::new();
            if let Some(i) = uia::dialog_around(&nodes)
                && let Ok(is_text) = self
                    .uia
                    .CreatePropertyCondition(UIA_ControlTypePropertyId, &VARIANT::from(uia::control::TEXT))
                && let Ok(found) = above[i].FindAll(TreeScope_Descendants, &is_text)
            {
                for k in 0..found.Length().unwrap_or(0).min(uia::DIALOG_NODES as i32) {
                    if let Ok(t) = found.GetElement(k)
                        && own(&t)
                        && !t.CurrentIsPassword().map(|b| b.as_bool()).unwrap_or(true)
                        && let Ok(name) = t.CurrentName()
                    {
                        texts.push(name.to_string());
                    }
                }
            }
            Some(uia::focus_report(&node(&focused), &nodes, &texts))
        }
    }
}
