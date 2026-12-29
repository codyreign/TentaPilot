//! Pure binding/epoch policy for the same-process synthetic WGC target.
use std::sync::{Arc, Mutex, atomic::{AtomicU64, Ordering}};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) struct WindowIdentity {
    pub hwnd: isize,
    pub pid: u32,
    pub process_started: u64,
    pub thread: u32,
    pub fixture_class: bool,
    pub visible: bool,
}

#[derive(Clone)]
pub struct CaptureEpoch(Arc<(AtomicU64, Mutex<()>)>);
impl CaptureEpoch {
    #[allow(dead_code)] // used when the diagnostic owns a synthetic window
    pub fn new() -> Self { Self(Arc::new((AtomicU64::new(1), Mutex::new(())))) }
    pub fn current(&self) -> u64 { self.0.0.load(Ordering::SeqCst) }
    // One-shot lease. A new session gets an entirely new epoch handle.
    pub fn revoke(&self) {
        self.0.0.store(0, Ordering::SeqCst);
        let _settled = self.0.1.lock().unwrap_or_else(|e| e.into_inner());
    }
    pub fn send_if_active<T>(&self, f: impl FnOnce() -> T) -> Option<T> {
        let _gate = self.0.1.lock().ok()?;
        (self.current() != 0).then(f)
    }
}

pub(crate) struct FixtureScope {
    epoch: CaptureEpoch,
    selected: WindowIdentity,
}
impl FixtureScope {
    pub(crate) fn bind(epoch: CaptureEpoch, own_pid: u32, selected: WindowIdentity) -> Result<Self, String> {
        if epoch.current() == 0 || own_pid == 0 || selected.pid != own_pid
            || selected.hwnd == 0 || selected.process_started == 0 || selected.thread == 0
            || !selected.fixture_class || !selected.visible
        {
            return Err("capture requires this process's selected visible synthetic window".into());
        }
        Ok(Self { epoch, selected })
    }
    pub(crate) fn allows(&self, observation: WindowIdentity) -> bool {
        self.epoch.current() != 0 && self.selected == observation
    }
    pub(crate) fn stop(&self) { self.epoch.revoke(); }
}

#[cfg(test)]
mod tests {
    use super::*;
    const ID: WindowIdentity = WindowIdentity {
        hwnd: 25, pid: 10, process_started: 500, thread: 70, fixture_class: true, visible: true,
    };

    #[test]
    fn only_exact_owned_visible_fixture_is_bound() {
        let epoch = CaptureEpoch::new();
        assert!(FixtureScope::bind(epoch.clone(), 11, ID).is_err());
        assert!(FixtureScope::bind(epoch.clone(), 10, WindowIdentity { fixture_class: false, ..ID }).is_err());
        let scope = FixtureScope::bind(epoch, 10, ID).unwrap();
        assert!(scope.allows(ID));
        for changed in [
            WindowIdentity { hwnd: 26, ..ID }, WindowIdentity { pid: 11, ..ID },
            WindowIdentity { process_started: 501, ..ID }, WindowIdentity { thread: 71, ..ID },
            WindowIdentity { fixture_class: false, ..ID }, WindowIdentity { visible: false, ..ID },
        ] { assert!(!scope.allows(changed)); }
    }
    #[test]
    fn combined_send_gate_refuses_both_media_after_stop() {
        let epoch = CaptureEpoch::new();
        let mut sent = Vec::new();
        assert!(epoch.send_if_active(|| sent.push("pcm")).is_some());
        assert!(epoch.send_if_active(|| sent.push("jpeg")).is_some());
        epoch.revoke();
        assert!(epoch.send_if_active(|| sent.push("late pcm")).is_none());
        assert!(epoch.send_if_active(|| sent.push("late jpeg")).is_none());
        assert_eq!(sent, ["pcm", "jpeg"]);
    }

    #[test]
    fn stop_revokes_inflight_and_never_rearms_old_scope() {
        let epoch = CaptureEpoch::new();
        let scope = FixtureScope::bind(epoch.clone(), 10, ID).unwrap();
        assert!(scope.allows(ID)); // immediately before capture/encoding
        epoch.revoke(); // stop while frame is outstanding
        assert!(!scope.allows(ID));
        assert!(epoch.send_if_active(|| panic!("revoked frame reached transport")).is_none());
        assert!(FixtureScope::bind(epoch, 10, ID).is_err());
        let next = FixtureScope::bind(CaptureEpoch::new(), 10, ID).unwrap();
        assert!(next.allows(ID));
        assert!(!scope.allows(ID));
        next.stop();
        assert!(!next.allows(ID));
    }
}
