//! WinMM routing for the desktop bar. Resolve persisted Core Audio endpoint
//! IDs on every open. A device number is only meaningful for this enumeration.
use super::{AUDIO, BLOCK, Mic, Pair, Speaker};
use serde::{Deserialize, Serialize};
use std::time::{Duration, Instant};
use windows::Win32::Foundation::PROPERTYKEY;
use windows::Win32::Media::Audio::*;
use windows::Win32::Media::Multimedia::{
    DRV_QUERYFUNCTIONINSTANCEID, DRV_QUERYFUNCTIONINSTANCEIDSIZE, DRVM_MAPPER_PREFERRED_GET,
};
use windows::Win32::System::Com::StructuredStorage::PropVariantToStringAlloc;
use windows::Win32::System::Com::{
    CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize,
    STGM_READ,
};
use windows::core::{GUID, PCWSTR};

const FRIENDLY_NAME: PROPERTYKEY = PROPERTYKEY {
    fmtid: GUID::from_u128(0xa45c254e_df1c_4efd_8020_67d146a850e0),
    pid: 14,
};

#[derive(Serialize)]
struct Endpoint {
    id: String,
    name: String,
    preferred: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Choice {
    mic: String,
    speaker: String,
}

#[derive(Clone, Copy)]
enum Side {
    Mic,
    Speaker,
}

impl Side {
    fn count(self) -> u32 {
        unsafe {
            match self {
                Self::Mic => waveInGetNumDevs(),
                Self::Speaker => waveOutGetNumDevs(),
            }
        }
    }

    // These specific WinMM messages take a device *number* cast to a handle.
    fn message(self, index: u32, code: u32, p: usize, q: usize) -> bool {
        let h = index as usize as *mut std::ffi::c_void;
        let status = unsafe {
            match self {
                Self::Mic => waveInMessage(Some(HWAVEIN(h)), code, Some(p), Some(q)),
                Self::Speaker => waveOutMessage(Some(HWAVEOUT(h)), code, p, q),
            }
        };
        status == 0
    }

    fn preferred(self) -> u32 {
        let mut id = WAVE_MAPPER;
        let mut flags = 0u32;
        if self.message(
            WAVE_MAPPER,
            DRVM_MAPPER_PREFERRED_GET,
            (&raw mut id) as usize,
            (&raw mut flags) as usize,
        ) {
            id
        } else {
            WAVE_MAPPER
        }
    }

    fn id(self, index: u32) -> Option<String> {
        let mut bytes = 0u32;
        if !self.message(index, DRV_QUERYFUNCTIONINSTANCEIDSIZE, (&raw mut bytes) as usize, 0)
            || !(4..=4096).contains(&bytes)
            || bytes % 2 != 0
        {
            return None;
        }
        let mut data = vec![0u16; bytes as usize / 2];
        if !self.message(
            index,
            DRV_QUERYFUNCTIONINSTANCEID,
            data.as_mut_ptr() as usize,
            bytes as usize,
        ) {
            return None;
        }
        let n = data.iter().position(|&v| v == 0)?;
        String::from_utf16(&data[..n]).ok().filter(|s| !s.is_empty())
    }

    fn resolve(self, choice: &str) -> Option<u32> {
        if choice.is_empty() {
            return Some(self.preferred());
        }
        (0..self.count()).find(|&i| self.id(i).as_deref() == Some(choice))
    }

    fn accepts(self, index: u32, choice: &str) -> bool {
        choice.is_empty() || self.id(index).as_deref() == Some(choice)
    }

    fn short_name(self, index: u32) -> Option<String> {
        let name = unsafe {
            match self {
                Self::Mic => {
                    let mut caps = WAVEINCAPSW::default();
                    if waveInGetDevCapsW(index as usize, &mut caps, size_of::<WAVEINCAPSW>() as u32) != 0 {
                        return None;
                    }
                    caps.szPname
                }
                Self::Speaker => {
                    let mut caps = WAVEOUTCAPSW::default();
                    if waveOutGetDevCapsW(index as usize, &mut caps, size_of::<WAVEOUTCAPSW>() as u32) != 0 {
                        return None;
                    }
                    caps.szPname
                }
            }
        };
        let n = name.iter().position(|&v| v == 0).unwrap_or(name.len());
        Some(String::from_utf16_lossy(&name[..n]))
    }

    fn endpoint(self, index: u32, preferred: u32, names: Option<&IMMDeviceEnumerator>) -> Endpoint {
        let id = self.id(index).unwrap_or_default();
        let name = names
            .and_then(|e| friendly_name(e, &id))
            .or_else(|| self.short_name(index))
            .unwrap_or_default();
        Endpoint {
            id,
            name,
            preferred: index == preferred,
        }
    }

    fn list(self, names: Option<&IMMDeviceEnumerator>) -> Vec<Endpoint> {
        let preferred = self.preferred();
        (0..self.count()).map(|i| self.endpoint(i, preferred, names)).collect()
    }
}

fn friendly_name(e: &IMMDeviceEnumerator, id: &str) -> Option<String> {
    if id.is_empty() {
        return None;
    }
    let wide: Vec<u16> = id.encode_utf16().chain(Some(0)).collect();
    unsafe {
        let device = e.GetDevice(PCWSTR(wide.as_ptr())).ok()?;
        let props = device.OpenPropertyStore(STGM_READ).ok()?;
        let v = props.GetValue(&FRIENDLY_NAME).ok()?;
        let ptr = PropVariantToStringAlloc(&v).ok()?;
        let label = ptr.to_string().ok();
        CoTaskMemFree(Some(ptr.0.cast()));
        label.filter(|s| !s.is_empty())
    }
}

fn with_names<T>(f: impl FnOnce(Option<&IMMDeviceEnumerator>) -> T) -> T {
    // Qt may have initialized an STA. Only balance our own successful COM call.
    let initialized = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) }.is_ok();
    let names: Option<IMMDeviceEnumerator> =
        unsafe { CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_INPROC_SERVER) }.ok();
    let result = f(names.as_ref());
    drop(names);
    if initialized {
        unsafe { CoUninitialize() };
    }
    result
}

fn encode(value: &impl Serialize, destination: &mut [u8]) -> i32 {
    let Ok(bytes) = serde_json::to_vec(value) else {
        return -1;
    };
    if bytes.len() > destination.len() {
        return -1;
    }
    destination[..bytes.len()].copy_from_slice(&bytes);
    bytes.len() as i32
}

/// # Safety
/// dest must be writable for capacity bytes. Catalog queries never open audio.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_audio_catalog(dest: *mut u8, capacity: usize) -> i32 {
    if dest.is_null() || !(1..=1_048_576).contains(&capacity) {
        return -1;
    }
    let out = unsafe { std::slice::from_raw_parts_mut(dest, capacity) };
    with_names(|e| {
        encode(
            &serde_json::json!({
                "mic": Side::Mic.list(e), "speaker": Side::Speaker.list(e)
            }),
            out,
        )
    })
}

fn speaker_for(choice: &str) -> Result<Speaker, i32> {
    let index = Side::Speaker.resolve(choice).ok_or(-3)?;
    let speaker = Speaker::open_on(index).map_err(|_| -5)?;
    if !choice.is_empty() && !speaker.device_index().is_some_and(|n| Side::Speaker.accepts(n, choice)) {
        return Err(-3);
    }
    Ok(speaker)
}

/// # Safety
/// request is length bytes of UTF-8 JSON. dest is a separate writable buffer
/// of capacity bytes. On error both native devices are released.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_open_devices(request: *const u8, length: usize, dest: *mut u8, capacity: usize) -> i32 {
    if request.is_null() || dest.is_null() || !(1..=16384).contains(&length) || !(1..=65536).contains(&capacity) {
        return -1;
    }
    let input = unsafe { std::slice::from_raw_parts(request, length) };
    let Ok(choice) = serde_json::from_slice::<Choice>(input) else {
        return -1;
    };
    let out = unsafe { std::slice::from_raw_parts_mut(dest, capacity) };
    AUDIO.with(|d| {
        if d.borrow().is_some() {
            return -1;
        }
        let Some(index) = Side::Mic.resolve(&choice.mic) else {
            return -2;
        };
        let speaker = match speaker_for(&choice.speaker) {
            Ok(device) => device,
            Err(code) => return code,
        };
        let Ok(mic) = Mic::open_on(index, |n| Side::Mic.accepts(n, &choice.mic)) else {
            return -4;
        };
        let result = with_names(|e| {
            let mic = mic.device_index().map(|i| Side::Mic.endpoint(i, WAVE_MAPPER, e));
            let speaker = speaker
                .device_index()
                .map(|i| Side::Speaker.endpoint(i, WAVE_MAPPER, e));
            encode(&serde_json::json!({"mic":mic,"speaker":speaker}), out)
        });
        if result > 0 {
            *d.borrow_mut() = Some(Pair { mic, speaker });
        }
        result
    })
}

/// # Safety
/// id points to length UTF-8 bytes. pcm points to size bytes of mono 24 kHz
/// PCM16 for the local ready cue. Playback never opens an input device.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_ready_cue(id: *const u8, length: usize, pcm: *const u8, size: usize) -> i32 {
    if id.is_null() || length > 8192 || pcm.is_null() || size == 0 || size > 24000 || size % 2 != 0 {
        return -1;
    }
    let Ok(route) = std::str::from_utf8(unsafe { std::slice::from_raw_parts(id, length) }) else {
        return -1;
    };
    let Ok(mut output) = speaker_for(route) else {
        return -1;
    };
    let samples = unsafe { std::slice::from_raw_parts(pcm, size) };
    let end = Instant::now() + Duration::from_secs(1);
    let mut chunks = samples.chunks(BLOCK);
    let mut pending = 0usize;
    while Instant::now() < end {
        pending = pending.saturating_sub(output.completed());
        if output.ready() {
            if let Some(chunk) = chunks.next() {
                let mut block = [0u8; BLOCK];
                block[..chunk.len()].copy_from_slice(chunk);
                if output.post(&block) != Ok(true) {
                    return -1;
                }
                pending += 1;
                continue;
            }
            if pending == 0 {
                return 1;
            }
        }
        std::thread::sleep(Duration::from_millis(3));
    }
    -1
}
