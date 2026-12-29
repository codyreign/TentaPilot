//! Authenticated, voice-only fake brain transport shared by the Windows
//! diagnostic and its Linux synthetic QA. Any tool request fails closed.
use std::time::{Duration, Instant};
use serde_json::{json, Value};
use crate::{media::{self, MediaKind}, protocol::{self, BrainEvent, ev},
    transport::{Incoming, Transport, WsTransport}};

pub enum Voice { Pcm(Vec<u8>), Flush, None }

pub struct OfflineWire {
    t: WsTransport,
    session: String,
    seq: u32,
    frames: u32,
    start: Instant,
}

impl OfflineWire {
    pub fn connect(request: &Value) -> Result<Self, String> {
        let port = request["port"].as_u64().and_then(|p| u16::try_from(p).ok()).filter(|p| *p > 0).ok_or("missing fixture port")?;
        let mut t = WsTransport::connect(&format!("ws://127.0.0.1:{port}/v1/session"), Duration::from_secs(2))?;
        t.bound_write(Duration::from_millis(50))?;
        let create = json!({
            "client":"freefall-windows/fixture","displays":[{"id":1,"origin":[0,0],"size":[640,480],"scale":1}],
            "mode":"dry-run","modes":["dry-run"],"input_backend":"dry-run","target_app":"SyntheticFixture",
            "capabilities":[],"platform":"windows","owner_nonce":request["nonce"],"owner_proof":request["client"]
        });
        t.send_text(protocol::encode(ev::SESSION_CREATE, None, 0., 1, &create))?;
        let mut session = None;
        let deadline = Instant::now() + Duration::from_secs(2);
        while Instant::now() < deadline {
            if let Some(raw) = t.recv(Duration::from_millis(20))? {
                let (event, data) = Self::text(raw)?;
                if let BrainEvent::SessionCreated(created) = event {
                    let expected = request["brain"].as_str().filter(|s| s.len() == 64).ok_or("missing brain proof")?;
                    let supplied = data["owner_proof"].as_str().ok_or("missing listener proof")?;
                    let diff = expected.bytes().zip(supplied.bytes()).fold(0u8, |d, (a,b)| d | (a ^ b));
                    if expected.len() != supplied.len() || diff != 0 { return Err("fixture listener proof mismatch".into()); }
                    session = Some(created.session);
                    break;
                }
            }
        }
        let session = session.ok_or("fixture identity not verified")?;
        t.send_text(protocol::encode(ev::LIVE_START, Some(&session), 0., 2,
            &json!({"provider":"fake:fixture","speak":true})))?;
        let deadline = Instant::now() + Duration::from_secs(2);
        while Instant::now() < deadline {
            if let Some(raw) = t.recv(Duration::from_millis(20))? {
                let (event, _) = Self::text(raw)?;
                if let BrainEvent::LiveState(s) = event {
                    if !s.on || s.provider.as_deref() != Some("fake:fixture") || s.audio_rate != Some(24_000) {
                        return Err("fixture requires fake:fixture and PCM16 24 kHz".into());
                    }
                    return Ok(Self { t, session, seq: 0, frames: 0, start: Instant::now() });
                }
            }
        }
        Err("fixture Live start timed out".into())
    }

    fn text(raw: Incoming) -> Result<(BrainEvent, Value), String> {
        let Incoming::Text(line) = raw else { return Err("unexpected fixture reply or closed connection".into()); };
        let event = BrainEvent::parse(&line)?;
        if matches!(event, BrainEvent::Commands(_) | BrainEvent::ConfirmRequest(_) | BrainEvent::AxQuery(_) | BrainEvent::Error(_)) {
            return Err("unsafe or failed event in audio-only fixture".into());
        }
        let json: Value = serde_json::from_str(&line).map_err(|_| "invalid fixture JSON")?;
        Ok((event, json["data"].clone()))
    }

    pub fn submit(&mut self, pcm: &[u8]) -> Result<(), String> {
        if pcm.len() != 960 { return Err("expected 20 ms PCM block".into()); }
        self.seq = self.seq.checked_add(1).ok_or("fixture sequence overflow")?;
        self.t.send_binary(media::encode(MediaKind::AudioIn, self.start.elapsed().as_secs_f64(), self.seq, pcm))
    }

    /// Accept only small fixture JPEGs. This transport never acquires pixels.
    pub fn submit_fixture_jpeg(&mut self, width:u32, height:u32, jpeg:&[u8]) -> Result<(),String> {
        if width == 0 || width > 640 || height == 0 || height > 480
            || jpeg.len() > 256_000 || !jpeg.starts_with(&[0xff,0xd8]) {
            return Err("invalid synthetic fixture image".into());
        }
        self.frames = self.frames.checked_add(1).ok_or("fixture frame count overflow")?;
        let ts = self.start.elapsed().as_secs_f64();
        self.t.send_binary(media::encode(MediaKind::ScreenFrame, ts, self.frames, jpeg))?;
        self.t.send_text(protocol::encode(ev::FRAME_META, Some(&self.session), ts,
            100 + u64::from(self.frames), &json!({"seq": self.frames, "width":width, "height":height,
                "display":1,"scale":1.0,"region":[0,0,width,height],"windows":1,"captured":ts})))
    }

    pub fn poll(&mut self) -> Result<Voice, String> {
        let Some(raw) = self.t.recv(Duration::from_millis(1))? else { return Ok(Voice::None); };
        if let Incoming::Binary(bytes) = raw {
            let (kind, _, _, pcm) = media::decode(&bytes)?;
            if kind != MediaKind::VoiceOut || pcm.len() != 960 { return Err("invalid voice fixture block".into()); }
            return Ok(Voice::Pcm(pcm.to_vec()));
        }
        let (event, _) = Self::text(raw)?;
        match event {
            BrainEvent::LiveActivity(a) if a.interrupted == Some(true) => Ok(Voice::Flush),
            BrainEvent::LiveState(s) if !s.on => Err("fixture stopped remotely".into()),
            _ => Ok(Voice::None),
        }
    }

    pub fn stop(mut self) -> Result<(), String> {
        self.t.send_text(protocol::encode(ev::LIVE_STOP, Some(&self.session), self.start.elapsed().as_secs_f64(), 3, &json!({})))?;
        let deadline = Instant::now() + Duration::from_millis(500);
        while Instant::now() < deadline {
            if let Some(raw) = self.t.recv(Duration::from_millis(10))? {
                if matches!(raw, Incoming::Binary(_)) { continue; } // drop, never play late data
                if matches!(Self::text(raw)?.0, BrainEvent::LiveState(s) if !s.on) { return Ok(()); }
            }
        }
        Err("fixture stop acknowledgement timed out; socket dropped".into())
    }
}
