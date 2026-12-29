//! Opt-in offline Windows speaker proof. Does not open a microphone,
//! capture the desktop, contact the brain, or use network credentials.
use std::f64::consts::TAU;
use std::ptr::{addr_of, read_volatile};
use std::time::{Duration, Instant};
use windows::Win32::Media::Audio::*;
use windows::core::PSTR;

const RATE: u32 = 24_000;
const SAMPLES: usize = RATE as usize / 5; // 200 ms

pub(crate) fn require(code: u32, action: &str) -> Result<(), String> {
    if code == 0 { Ok(()) } else { Err(format!("{action}: Windows audio error {code}")) }
}

pub(crate) fn play() -> Result<(), String> {
    // Soft, edged 440 Hz fixture, independent of speaker volume settings.
    let mut bytes = Vec::with_capacity(SAMPLES * 2);
    for i in 0..SAMPLES {
        let ramp = i.min(SAMPLES - i - 1).min(240) as f64 / 240.0;
        let sample = (1200.0 * ramp * (TAU * 440.0 * i as f64 / f64::from(RATE)).sin()) as i16;
        bytes.extend_from_slice(&sample.to_le_bytes());
    }
    play_pcm(bytes, Duration::from_secs(2))?;
    println!("Offline speaker fixture passed: 200 ms PCM tone sent to the default output device. No microphone or network used.");
    Ok(())
}

pub(crate) fn format() -> WAVEFORMATEX {
    WAVEFORMATEX { wFormatTag: WAVE_FORMAT_PCM as u16, nChannels: 1,
        nSamplesPerSec: RATE, nAvgBytesPerSec: RATE * 2, nBlockAlign: 2,
        wBitsPerSample: 16, cbSize: 0 }
}

/// A one-second local-only audio source and playback witness. Empty or piped
/// stdin never opens a device. No output file, socket, or background service.
pub(crate) fn capture_and_echo() -> Result<(), String> {
    use std::io::{self, IsTerminal, Write};
    if !io::stdin().is_terminal() {
        return Err("microphone fixture requires an interactive terminal".into());
    }
    eprintln!("Local microphone test: capture one second on the default mic, then play it once on the default output. Use headphones. Nothing is saved or sent. Type START to begin, or press Enter to cancel. Ctrl+C ends the test.");
    io::stderr().flush().map_err(|e| e.to_string())?;
    let mut consent = String::new();
    io::stdin().read_line(&mut consent).map_err(|e| e.to_string())?;
    if consent.trim() != "START" {
        println!("Cancelled. No audio device opened.");
        return Ok(());
    }
    let bytes = capture_one_second()?;
    if bytes.is_empty() {
        return Err("no audio was returned by the default microphone".into());
    }
    // Round-trip through the in-memory fixture; never open a socket.
    if bytes.len() % 960 != 0 {
        return Err("microphone did not return whole 20 ms PCM blocks".into());
    }
    println!("Microphone returned {} local 20 ms PCM blocks. Playing back once.", bytes.len() / 960);
    let echoed = freefall_client_core::session::offline_pcm_echo(&bytes)?;
    drop(bytes);
    play_pcm(echoed, Duration::from_secs(3))?;
    println!("Local microphone and speaker fixture finished. No audio saved or sent.");
    Ok(())
}

fn capture_one_second() -> Result<Vec<u8>, String> {
    let mut samples = vec![0u8; RATE as usize * 2];
    let fmt = format();
    let header_size = std::mem::size_of::<WAVEHDR>() as u32;
    let mut device = HWAVEIN::default();
    let mut header = Box::new(WAVEHDR {
        lpData: PSTR(samples.as_mut_ptr()), dwBufferLength: samples.len() as u32,
        ..Default::default()
    });
    // The prepared header and sample allocation stay at fixed heap addresses.
    // Do not inspect samples before WinMM returns ownership.
    unsafe {
        require(waveInOpen(Some(&mut device), WAVE_MAPPER, &fmt,
            None, None, CALLBACK_NULL), "open default 24 kHz PCM microphone")?;
        if let Err(err) = require(waveInPrepareHeader(device, &mut *header, header_size), "prepare microphone") {
            let _ = waveInClose(device);
            return Err(err);
        }
        let mut result = require(waveInAddBuffer(device, &mut *header, header_size), "queue microphone")
            .and_then(|_| require(waveInStart(device), "start microphone"));
        if result.is_ok() {
            let end = Instant::now() + Duration::from_secs(3);
            while read_volatile(addr_of!((*header).dwFlags)) & WHDR_DONE == 0 {
                if Instant::now() >= end {
                    result = Err("microphone fixture timed out".into());
                    break;
                }
                std::thread::sleep(Duration::from_millis(5));
            }
        }
        let _ = waveInReset(device);
        let unprepare = require(waveInUnprepareHeader(device, &mut *header, header_size), "release microphone header");
        let close = require(waveInClose(device), "close microphone");
        if let Err(err) = unprepare {
            // If a failing driver still holds pointers, never free early.
            std::mem::forget(samples);
            std::mem::forget(header);
            return Err(err);
        }
        result.and(close)?;
        let count = header.dwBytesRecorded as usize;
        if count > samples.len() {
            return Err("invalid microphone byte count".into());
        }
        samples.truncate(count);
    }
    Ok(samples)
}

fn play_pcm(mut bytes: Vec<u8>, timeout: Duration) -> Result<(), String> {
    let fmt = format();
    let mut device = HWAVEOUT::default();
    let mut header = Box::new(WAVEHDR {
        lpData: PSTR(bytes.as_mut_ptr()),
        dwBufferLength: bytes.len() as u32,
        ..Default::default()
    });
    let header_size = std::mem::size_of::<WAVEHDR>() as u32;
    // The Windows driver holds these pointers only after prepare succeeds.
    // The heap allocations do not move while a driver owns their addresses.
    unsafe {
        require(waveOutOpen(Some(&mut device), WAVE_MAPPER, &fmt,
            None, None, CALLBACK_NULL), "open default 24 kHz PCM output")?;
        if let Err(err) = require(waveOutPrepareHeader(device, &mut *header, header_size), "prepare output") {
            let _ = waveOutClose(device);
            return Err(err);
        }
        let mut result = require(waveOutWrite(device, &mut *header, header_size), "queue tone");
        if result.is_ok() {
            let end = Instant::now() + timeout;
            // Poll for ownership handback, never extend the fixture indefinitely.
            while read_volatile(addr_of!((*header).dwFlags)) & WHDR_DONE == 0 {
                if Instant::now() >= end {
                    result = Err("speaker fixture timed out".into());
                    break;
                }
                std::thread::sleep(Duration::from_millis(5));
            }
        }
        let _ = waveOutReset(device);
        let unprepare = require(waveOutUnprepareHeader(device, &mut *header, header_size), "release output header");
        if unprepare.is_err() {
            // An unhealthy driver might still own the pointers. Keep them valid
            // until this dedicated CLI invocation terminates, never free early.
            std::mem::forget(bytes);
            std::mem::forget(header);
        }
        let close = require(waveOutClose(device), "close output device");
        result.and(unprepare).and(close)?;
    }
    Ok(())
}
