//! Keep the native process identity for Chrome peer checks and billing owner
//! lifetime. Only run our fixed module using the private, isolated interpreter.
use std::{env, ffi::OsStr, os::windows::ffi::OsStrExt, ptr};
use windows::{
    Win32::System::LibraryLoader::{
        GetProcAddress, LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR, LOAD_LIBRARY_SEARCH_SYSTEM32, LoadLibraryExW,
    },
    core::{PCWSTR, s},
};

fn wide(s: &OsStr) -> Vec<u16> {
    s.encode_wide().chain([0]).collect()
}

fn run(role: &str) -> Option<i32> {
    let exe = env::current_exe().ok()?;
    let home = if role == "desktop" {
        exe.parent()?
    } else {
        exe.ancestors().nth(3)?
    };
    let python = home.join("brain/python/python313.dll");
    let file = wide(python.as_os_str());
    let channel = option_env!("TENTA_CHANNEL").unwrap_or("TentaPilotChrome/preview");
    let edition = option_env!("TENTA_EDITION").unwrap_or("community");
    let profile = option_env!("TENTA_PROFILE").unwrap_or("");
    let mut args = vec![wide(exe.as_os_str())];
    for arg in ["-I", "-B", "-m", "tentapilot", role, channel, edition, profile] {
        args.push(wide(OsStr::new(arg)));
    }
    args.extend(env::args_os().skip(1).map(|s| wide(&s)));
    let mut pointers: Vec<_> = args.iter_mut().map(|a| a.as_mut_ptr()).collect();
    pointers.push(ptr::null_mut());
    // SAFETY: absolute private DLL path, documented CPython Py_Main ABI.
    // All UTF-16 buffers and the library live until the interpreter exits.
    unsafe {
        let module = LoadLibraryExW(
            PCWSTR(file.as_ptr()),
            None,
            LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32,
        )
        .ok()?;
        let entry = GetProcAddress(module, s!("Py_Main"))?;
        let main: unsafe extern "C" fn(i32, *mut *mut u16) -> i32 = std::mem::transmute(entry);
        Some(main(args.len() as i32, pointers.as_mut_ptr()))
    }
}

pub fn start(role: &str) -> ! {
    std::process::exit(run(role).unwrap_or(111))
}
