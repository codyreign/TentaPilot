//! Shared WinMM duplex devices. Headers stay pinned until unprepared.
use crate::audio_fixture::{format, require};
use std::ptr::{addr_of, read_volatile};
use windows::Win32::Media::Audio::*;
use windows::core::PSTR;

pub(crate) const BLOCK: usize = 960; // 20 ms at 24 kHz PCM16 mono
const SLOTS: usize = 4;
const HEAD: u32 = std::mem::size_of::<WAVEHDR>() as u32;

struct Buffer {
    header: Box<WAVEHDR>,
    bytes: Box<[u8; BLOCK]>,
}
impl Buffer {
    fn new() -> Self {
        let mut bytes = Box::new([0u8; BLOCK]);
        let header = Box::new(WAVEHDR {
            lpData: PSTR(bytes.as_mut_ptr()),
            dwBufferLength: BLOCK as u32,
            ..Default::default()
        });
        Self { header, bytes }
    }
    fn done(&self) -> bool {
        // Driver asynchronously changes WHDR_DONE; bytes are only accessed
        // before submit or after driver marks the buffer returned.
        unsafe { read_volatile(addr_of!((*self.header).dwFlags)) & WHDR_DONE != 0 }
    }
}

pub(crate) struct Mic {
    handle: HWAVEIN,
    buffers: Vec<Buffer>,
    next: usize,
}
impl Mic {
    pub(crate) fn open() -> Result<Self, String> {
        Self::open_on(WAVE_MAPPER, |_| true)
    }

    pub(crate) fn open_on(index: u32, accept: impl FnOnce(u32) -> bool) -> Result<Self, String> {
        let mut handle = HWAVEIN::default();
        unsafe {
            require(
                waveInOpen(Some(&mut handle), index, &format(), None, None, CALLBACK_NULL),
                "open duplex microphone",
            )?;
        }
        let mut dev = Self {
            handle,
            buffers: Vec::with_capacity(SLOTS),
            next: 0,
        };
        // Re-check the open handle before preparing a buffer or starting capture.
        // Windows can renumber devices between enumeration and waveInOpen.
        if index != WAVE_MAPPER && !dev.device_index().is_some_and(accept) {
            return Err("microphone selection changed".into());
        }
        for _ in 0..SLOTS {
            let mut buf = Buffer::new();
            unsafe {
                require(
                    waveInPrepareHeader(handle, &mut *buf.header, HEAD),
                    "prepare duplex microphone",
                )?;
            }
            dev.buffers.push(buf);
            let buf = dev.buffers.last_mut().unwrap();
            unsafe {
                require(
                    waveInAddBuffer(handle, &mut *buf.header, HEAD),
                    "queue duplex microphone",
                )?;
            }
        }
        unsafe {
            require(waveInStart(handle), "start duplex microphone")?;
        }
        Ok(dev)
    }
    pub(crate) fn device_index(&self) -> Option<u32> {
        let mut index = WAVE_MAPPER;
        let result = unsafe { waveInGetID(self.handle, &mut index) };
        (result == 0 && index != WAVE_MAPPER).then_some(index)
    }
    pub(crate) fn poll(&mut self) -> Result<Option<[u8; BLOCK]>, String> {
        let b = &mut self.buffers[self.next];
        if !b.done() {
            return Ok(None);
        }
        let len = b.header.dwBytesRecorded as usize;
        if len != BLOCK {
            return Err("default mic returned a partial 20 ms buffer".into());
        }
        let pcm = *b.bytes;
        b.header.dwBytesRecorded = 0;
        unsafe {
            require(
                waveInAddBuffer(self.handle, &mut *b.header, HEAD),
                "requeue duplex microphone",
            )?;
        }
        self.next = (self.next + 1) % SLOTS;
        Ok(Some(pcm))
    }
}
impl Mic {
    pub(crate) fn shutdown(&mut self) -> Result<(), String> {
        let handle = std::mem::take(&mut self.handle);
        if handle.is_invalid() {
            return Ok(());
        }
        unsafe {
            let mut ok = waveInReset(handle) == 0;
            for mut buf in self.buffers.drain(..) {
                if waveInUnprepareHeader(handle, &mut *buf.header, HEAD) != 0 {
                    // A failed driver may still own these pointers.
                    std::mem::forget(buf);
                    ok = false;
                }
            }
            ok &= waveInClose(handle) == 0;
            if !ok {
                return Err("Windows did not confirm audio release".into());
            }
        }
        Ok(())
    }
}
impl Drop for Mic {
    fn drop(&mut self) {
        let _ = self.shutdown();
    }
}

pub(crate) struct Speaker {
    handle: HWAVEOUT,
    buffers: Vec<(Buffer, bool)>,
    next: usize,
}
impl Speaker {
    pub(crate) fn open() -> Result<Self, String> {
        Self::open_on(WAVE_MAPPER)
    }

    pub(crate) fn open_on(index: u32) -> Result<Self, String> {
        let mut handle = HWAVEOUT::default();
        unsafe {
            require(
                waveOutOpen(Some(&mut handle), index, &format(), None, None, CALLBACK_NULL),
                "open duplex speaker",
            )?;
        }
        let mut dev = Self {
            handle,
            buffers: Vec::with_capacity(SLOTS),
            next: 0,
        };
        for _ in 0..SLOTS {
            let mut buf = Buffer::new();
            unsafe {
                require(
                    waveOutPrepareHeader(handle, &mut *buf.header, HEAD),
                    "prepare duplex speaker",
                )?;
            }
            dev.buffers.push((buf, false));
        }
        Ok(dev)
    }
    pub(crate) fn device_index(&self) -> Option<u32> {
        let mut index = WAVE_MAPPER;
        let result = unsafe { waveOutGetID(self.handle, &mut index) };
        (result == 0 && index != WAVE_MAPPER).then_some(index)
    }
    pub(crate) fn flush(&mut self) -> Result<(), String> {
        unsafe { require(waveOutReset(self.handle), "flush fixture speaker") }
    }
    // False means backpressure. Keep the current chunk until the device accepts it.
    pub(crate) fn completed(&mut self) -> usize {
        let mut count = 0;
        for (buf, queued) in &mut self.buffers {
            if *queued && buf.done() {
                *queued = false;
                count += 1;
            }
        }
        count
    }
    pub(crate) fn ready(&self) -> bool {
        !self.buffers[self.next].1
    }
    pub(crate) fn post(&mut self, pcm: &[u8]) -> Result<bool, String> {
        if pcm.len() != BLOCK {
            return Err("Invalid audio length".into());
        }
        let (b, queued) = &mut self.buffers[self.next];
        if *queued && !b.done() {
            return Ok(false);
        }
        for (raw, target) in pcm.chunks_exact(2).zip(b.bytes.chunks_exact_mut(2)) {
            let sample = i16::from_le_bytes([raw[0], raw[1]]) / 4;
            target.copy_from_slice(&sample.to_le_bytes());
        }
        unsafe {
            require(waveOutWrite(self.handle, &mut *b.header, HEAD), "post duplex speaker")?;
        }
        *queued = true;
        self.next = (self.next + 1) % SLOTS;
        Ok(true)
    }
}
impl Speaker {
    pub(crate) fn shutdown(&mut self) -> Result<(), String> {
        let handle = std::mem::take(&mut self.handle);
        if handle.is_invalid() {
            return Ok(());
        }
        unsafe {
            let mut ok = waveOutReset(handle) == 0;
            for (mut buf, _) in self.buffers.drain(..) {
                if waveOutUnprepareHeader(handle, &mut *buf.header, HEAD) != 0 {
                    // A failed driver may still own these pointers.
                    std::mem::forget(buf);
                    ok = false;
                }
            }
            ok &= waveOutClose(handle) == 0;
            if !ok {
                return Err("Windows did not confirm audio release".into());
            }
        }
        Ok(())
    }
}
impl Drop for Speaker {
    fn drop(&mut self) {
        let _ = self.shutdown();
    }
}
