//! Local speech qualification before either speech provider receives a turn.
//! One device thread, PCM16 mono at 24 kHz, 20 ms per call. Short lookbehind
//! protects initial consonants. Drop all state at every device close.
use super::BLOCK;
use earshot::Detector;
use std::cell::RefCell;

const LEAD: usize = 8;
const TRACE: usize = 80; // 4 kHz playback correlation only
const HISTORY: usize = TRACE * 24;

struct Focus {
    detector: Detector,
    part: [i16; 256],
    used: usize,
    speaker: Vec<f32>,
    age: usize,
    lead: [[u8; BLOCK]; LEAD],
    cursor: usize,
    votes: u8,
    hold: usize,
    floor: f32,
    voice: f32,
}

fn trace(bytes: &[u8]) -> [f32; TRACE] {
    let mut out = [0.; TRACE];
    for (dst, samples) in out.iter_mut().zip(bytes.chunks_exact(12)) {
        *dst = samples
            .chunks_exact(2)
            .map(|pair| i16::from_le_bytes([pair[0], pair[1]]) as f32)
            .sum::<f32>()
            / 6.;
    }
    out
}

impl Focus {
    fn new() -> Self {
        Self {
            detector: Detector::default(),
            part: [0; 256],
            used: 0,
            speaker: Vec::with_capacity(HISTORY),
            age: usize::MAX,
            lead: [[0; BLOCK]; LEAD],
            cursor: 0,
            votes: 0,
            hold: 0,
            floor: 20.,
            voice: 0.,
        }
    }

    fn reference(&mut self, block: &[u8]) {
        if self.speaker.len() >= HISTORY {
            self.speaker.drain(..TRACE);
        }
        self.speaker.extend_from_slice(&trace(block));
        self.age = 0;
    }

    fn echo(&self, block: &[u8]) -> bool {
        if self.speaker.len() < TRACE {
            return false;
        }
        let input = trace(block);
        let energy = input.iter().map(|v| v * v).sum::<f32>();
        if energy < TRACE as f32 * 16. * 16. {
            return false;
        }
        // Either polarity is possible. The speaker ring includes queued
        // output as well as the tail of the preceding reply.
        self.speaker.windows(TRACE).any(|slice| {
            let mut power = 0.;
            let mut dot = 0.;
            for (&x, &y) in input.iter().zip(slice) {
                power += y * y;
                dot += x * y;
            }
            power > TRACE as f32 * 30. * 30. && dot * dot > 0.58 * 0.58 * energy * power
        })
    }

    fn score(&mut self, block: &[u8]) -> (f32, f32) {
        let mut score = 0.;
        let mut energy = 0.;
        // 480 samples -> 320 samples. Integrate each 1.5-sample interval,
        // preserving fractional phase and the detector's 16 ms frame state.
        for triple in block.chunks_exact(6) {
            let a = i16::from_le_bytes([triple[0], triple[1]]) as i32;
            let b = i16::from_le_bytes([triple[2], triple[3]]) as i32;
            let c = i16::from_le_bytes([triple[4], triple[5]]) as i32;
            for x in [(2 * a + b) / 3, (2 * c + b) / 3] {
                self.part[self.used] = x as i16;
                energy += (x * x) as f32;
                self.used += 1;
                if self.used == self.part.len() {
                    score = self.detector.predict_i16(&self.part);
                    self.used = 0;
                }
            }
        }
        (score, (energy / 320.).sqrt())
    }

    fn process(&mut self, raw: &[u8], out: &mut [u8], playing: bool, finish: bool) {
        self.age = self.age.saturating_add(1);
        if self.age > 24 {
            self.speaker.clear();
        }
        if playing && finish {
            // A clean boundary also prevents a muted fragment appearing
            // after playback. Only reset the neural state at entry.
            if self.hold != 0 || self.votes != 0 || self.used != 0 {
                self.detector.reset();
            }
            self.used = 0;
            self.votes = 0;
            self.hold = 0;
            self.lead.fill([0; BLOCK]);
            out.fill(0);
            return;
        }
        let echo = self.echo(raw);
        let block = if echo { &[0; BLOCK][..] } else { raw };
        let (speech, rms) = self.score(block);
        if speech < 0.12 && !echo && self.hold == 0 {
            // Follow a steady fan, without letting a single knock raise
            // the threshold enough to hide the next request.
            let goal = rms.min(self.floor * 2. + 30.).clamp(12., 1000.);
            self.floor += 0.055 * (goal - self.floor);
        }
        let strong = playing || self.age <= 5;
        let minimum = if strong {
            (self.floor * 2.0).max(85.).max(self.voice * 0.18)
        } else {
            (self.floor * 1.45).max(42.).max(self.voice * 0.065)
        };
        let voiced = speech >= if strong { 0.72 } else { 0.48 } && rms >= minimum;
        self.votes = (self.votes << 1) | u8::from(voiced);
        let qualified = if strong {
            (self.votes & 0x3f).count_ones() >= 4
        } else {
            (self.votes & 0x0f).count_ones() >= 2
        };
        if qualified {
            self.hold = LEAD + 10;
            if voiced && !strong {
                self.voice += (rms.clamp(100., 4200.) - self.voice) * 0.04;
            }
        }
        if self.hold > 0 {
            out.copy_from_slice(&self.lead[self.cursor]);
            self.hold -= 1;
        } else {
            out.fill(0);
        }
        self.lead[self.cursor].copy_from_slice(block);
        self.cursor = (self.cursor + 1) % LEAD;
    }
}

thread_local! {
    static LOCAL: RefCell<Option<Focus>> = const { RefCell::new(None) };
}

pub(super) fn reset() {
    LOCAL.with(|slot| *slot.borrow_mut() = None);
}

/// # Safety
/// Input is one initialized PCM block. Output, when required, must be
/// writable for one whole block and disjoint from the input.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_voice(src: *const u8, dst: *mut u8, len: usize, mode: u32) -> i32 {
    if src.is_null() || len != BLOCK || mode > 3 || (mode != 3 && (dst.is_null() || src == dst)) {
        return -1;
    }
    let input = unsafe { std::slice::from_raw_parts(src, len) };
    LOCAL.with(|slot| {
        let mut owner = slot.borrow_mut();
        let focus = owner.get_or_insert_with(Focus::new);
        if mode == 3 {
            focus.reference(input);
        } else {
            let dest = unsafe { std::slice::from_raw_parts_mut(dst, len) };
            focus.process(input, dest, mode != 0, mode == 2);
        }
    });
    1
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn playback_match_rejects_attenuated_and_inverted_audio() {
        let mut f = Focus::new();
        let mut reference = [0; BLOCK];
        let mut mic = [0; BLOCK];
        let mut seed = 32u32;
        for i in (0..BLOCK).step_by(2) {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let v = (seed >> 16) as i16;
            reference[i..i + 2].copy_from_slice(&v.to_le_bytes());
            mic[i..i + 2].copy_from_slice(&(v / (-6)).to_le_bytes());
        }
        f.reference(&reference);
        assert!(f.echo(&mic));
        assert!(!f.echo(&[0; BLOCK]));
        for _ in 0..26 {
            f.process(&[0; BLOCK], &mut [0; BLOCK], false, false);
        }
        assert!(!f.echo(&mic));
    }
    #[test]
    fn finish_replies_flushes_all_lookbehind() {
        let mut f = Focus::new();
        f.hold = 20;
        f.lead.fill([41; BLOCK]);
        let mut out = [42; BLOCK];
        f.process(&[2; BLOCK], &mut out, true, true);
        assert_eq!(out, [0; BLOCK]);
        assert_eq!(f.hold, 0);
        assert!(f.lead.iter().flatten().all(|&b| b == 0));
    }
}
