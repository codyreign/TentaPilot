//! Credentials never go to a command line, inherited environment or media pipe.
use windows::Win32::Foundation::HWND;
use windows::Win32::Security::Credentials::*;
use windows::core::{PCWSTR, PWSTR, w};

struct Secret([u16; 513]);
impl Drop for Secret {
    fn drop(&mut self) {
        for unit in &mut self.0 {
            unsafe {
                std::ptr::write_volatile(unit, 0);
            }
        }
    }
}

// Non-secret availability marker, scoped to this Windows account. Never used
// by the authorization gate. The actual key is fetched only after reservation.
fn marker() -> Option<Vec<u16>> {
    let name = option_env!("FREEFALL_VAULT_TARGET")?;
    Some(format!("{name}/ready").encode_utf16().chain(Some(0)).collect())
}
#[cfg(not(test))]
pub fn configured() -> bool {
    matches!(setup_status(), SetupStatus::Ready)
}

// These codes are also used by the desktop ABI. A missing project build or a
// marker read failure must never be presented as a request for a new key.
#[cfg(not(test))]
#[repr(i32)]
pub enum SetupStatus {
    Unavailable = -2,
    Unbound = -1,
    Missing = 0,
    Ready = 1,
}

#[cfg(not(test))]
pub fn setup_status() -> SetupStatus {
    use windows::Win32::Foundation::ERROR_NOT_FOUND;
    use windows::core::HRESULT;
    let Some(target) = marker() else {
        return SetupStatus::Unbound;
    };
    let mut ptr = std::ptr::null_mut();
    unsafe {
        if let Err(error) = CredReadW(PCWSTR(target.as_ptr()), CRED_TYPE_GENERIC, None, &mut ptr) {
            return if error.code() == HRESULT::from_win32(ERROR_NOT_FOUND.0) {
                SetupStatus::Missing
            } else {
                SetupStatus::Unavailable
            };
        }
        if ptr.is_null() {
            return SetupStatus::Unavailable;
        }
        let ready = (*ptr).Persist == CRED_PERSIST_LOCAL_MACHINE
            && (*ptr).CredentialBlobSize == 1
            && !(*ptr).CredentialBlob.is_null()
            && *(*ptr).CredentialBlob == 1;
        CredFree(ptr.cast());
        if ready { SetupStatus::Ready } else { SetupStatus::Unavailable }
    }
}

pub fn enroll(parent: HWND) -> Result<bool, &'static str> {
    let Some(name) = option_env!("FREEFALL_VAULT_TARGET") else {
        return Err("Project binding is missing.");
    };
    let mut target: Vec<_> = name.encode_utf16().chain(Some(0)).collect();
    let mut username = [0u16; 514];
    for (unit, c) in username.iter_mut().zip("Freefall Realtime Pilot".encode_utf16()) {
        *unit = c;
    }
    let mut secret = Secret([0; 513]);
    let prompt = CREDUI_INFOW {
        cbSize: std::mem::size_of::<CREDUI_INFOW>() as u32,
        hwndParent: parent,
        pszCaptionText: w!("TentaPilot   /   Project key"),
        pszMessageText: w!(
            "In the password field, enter the restricted Realtime key for Freefall Realtime Pilot. Windows Credential Manager stores it for your account on this PC. Never enter a Windows password."
        ),
        ..Default::default()
    };
    unsafe {
        let status = CredUIPromptForCredentialsW(
            Some(&prompt),
            PCWSTR(target.as_ptr()),
            None,
            0,
            &mut username,
            &mut secret.0,
            None,
            CREDUI_FLAGS_GENERIC_CREDENTIALS
                | CREDUI_FLAGS_ALWAYS_SHOW_UI
                | CREDUI_FLAGS_DO_NOT_PERSIST
                | CREDUI_FLAGS_KEEP_USERNAME
                | CREDUI_FLAGS_EXCLUDE_CERTIFICATES,
        );
        if status.0 == 1223 {
            return Ok(false);
        }
        if status.0 != 0 {
            return Err("The Windows credential prompt could not open.");
        }
        let n = secret.0.iter().position(|u| *u == 0).unwrap_or_default();
        if n < 32
            || !secret.0[..n].iter().copied().take(8).eq("sk-proj-".encode_utf16())
            || !secret.0[..n]
                .iter()
                .all(|u| matches!(*u,45|48..=57|65..=90|95|97..=122))
        {
            return Err("A restricted project key is required.");
        }
        let entry = CREDENTIALW {
            Type: CRED_TYPE_GENERIC,
            TargetName: PWSTR(target.as_mut_ptr()),
            Persist: CRED_PERSIST_LOCAL_MACHINE,
            UserName: PWSTR(username.as_mut_ptr()),
            CredentialBlobSize: (n * 2) as u32,
            CredentialBlob: secret.0.as_mut_ptr().cast(),
            ..Default::default()
        };
        CredWriteW(&entry, 0).map_err(|_| "Windows Credential Manager could not save the key.")?;
    }
    if let Some(mut target) = marker() {
        let mut ok = 1u8;
        let entry = CREDENTIALW {
            Type: CRED_TYPE_GENERIC,
            TargetName: PWSTR(target.as_mut_ptr()),
            Persist: CRED_PERSIST_LOCAL_MACHINE,
            UserName: PWSTR(username.as_mut_ptr()),
            CredentialBlobSize: 1,
            CredentialBlob: &mut ok,
            ..Default::default()
        };
        unsafe {
            CredWriteW(&entry, 0).map_err(|_| "Project key saved but setup status could not be saved.")?;
        }
    }
    Ok(true)
}
