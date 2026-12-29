//! Small WinMM / credential ABI for the desktop bar. The audio thread owns both
//! devices. The desktop only sees levels and endpoint details, never captured media or a bearer key.
#![cfg(windows)]
#[allow(dead_code)]
#[path = "../../windows/src/audio_fixture.rs"]
mod audio_fixture;
#[path = "../../windows/src/devices.rs"]
mod devices;
mod endpoints;
#[path = "../../windows/src/live_vault.rs"]
mod live_vault;
mod voice;
mod window;
use devices::{BLOCK, Mic, Speaker};
use std::cell::RefCell;
use windows::Win32::Foundation::HWND;

struct Pair {
    mic: Mic,
    speaker: Speaker,
}
thread_local! {
    static AUDIO: RefCell<Option<Pair>> = const {RefCell::new(None)};
}
fn run(op: impl FnOnce(&mut Pair) -> Result<i32, String>) -> i32 {
    AUDIO.with(|d| d.borrow_mut().as_mut().and_then(|a| op(a).ok()).unwrap_or(-1))
}
#[unsafe(no_mangle)]
pub extern "C" fn ff_open() -> i32 {
    AUDIO.with(|d| {
        if d.borrow().is_some() {
            return -1;
        }
        if let Ok(speaker) = Speaker::open() {
            if let Ok(mic) = Mic::open() {
                *d.borrow_mut() = Some(Pair { mic, speaker });
                return 1;
            }
        }
        -1
    })
}
/// # Safety
/// dest must point to a writable 960-byte array for the duration of this call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_input(dest: *mut u8, len: usize) -> i32 {
    if dest.is_null() || len != BLOCK {
        return -1;
    }
    run(|a| match a.mic.poll()? {
        None => Ok(0),
        Some(block) => {
            unsafe {
                std::ptr::copy_nonoverlapping(block.as_ptr(), dest, BLOCK);
            }
            Ok(1)
        }
    })
}
/// # Safety
/// src must point to 960 initialized bytes for the duration of this call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_output(src: *const u8, len: usize) -> i32 {
    if src.is_null() || len != BLOCK {
        return -1;
    }
    run(|a| {
        if !a.speaker.ready() {
            return Ok(0);
        }
        Ok(i32::from(
            a.speaker.post(unsafe { std::slice::from_raw_parts(src, len) })?,
        ))
    })
}
#[unsafe(no_mangle)]
pub extern "C" fn ff_completed() -> i32 {
    run(|a| Ok(a.speaker.completed() as i32))
}
#[unsafe(no_mangle)]
pub extern "C" fn ff_cut() -> i32 {
    run(|a| {
        a.speaker.flush()?;
        a.speaker.completed();
        Ok(1)
    })
}
#[unsafe(no_mangle)]
pub extern "C" fn ff_close() -> i32 {
    voice::reset();
    AUDIO.with(|d| {
        if let Some(mut a) = d.borrow_mut().take() {
            let out = a.speaker.shutdown();
            let input = a.mic.shutdown();
            if input.is_err() || out.is_err() {
                return -1;
            }
        }
        1
    })
}
#[cfg(not(test))]
#[unsafe(no_mangle)]
pub extern "C" fn ff_configured() -> i32 {
    i32::from(live_vault::configured())
}
/// Read only the non-secret enrollment marker. Never prompt or load a key.
#[cfg(not(test))]
#[unsafe(no_mangle)]
pub extern "C" fn ff_project_status() -> i32 {
    live_vault::setup_status() as i32
}
#[unsafe(no_mangle)]
pub extern "C" fn ff_setup(parent: isize) -> i32 {
    live_vault::enroll(HWND(parent as *mut _))
        .map(i32::from)
        .unwrap_or(-1)
}
