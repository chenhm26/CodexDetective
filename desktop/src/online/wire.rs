//! Binary snapshots compatible with the desktop v1 relay. It accepts standalone records only.
use aes_gcm::{
    Aes256Gcm, KeyInit, Nonce,
    aead::{Aead, Payload},
};
use anyhow::{Context, Result, ensure};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use hkdf::Hkdf;
use hmac::{Hmac, Mac};
use sha2::Sha256;
use std::collections::BTreeMap;

pub type Device = [u8; 12];
pub type Marker = [u8; 8];
type Auth = Hmac<Sha256>;
fn mac(key: &[u8], parts: &[&[u8]]) -> Result<Auth> {
    let mut h = <Auth as Mac>::new_from_slice(key)?;
    for part in parts {
        h.update(part)
    }
    Ok(h)
}
pub fn random<const N: usize>() -> Result<[u8; N]> {
    let mut data = [0; N];
    getrandom::fill(&mut data)?;
    Ok(data)
}
pub fn invite(scope: &str) -> Result<String> {
    let seed = random::<24>()?;
    let tag = mac(&seed, &[b"verify-v1", scope.as_bytes()])?
        .finalize()
        .into_bytes();
    Ok(URL_SAFE_NO_PAD.encode([&seed[..], &tag[..6]].concat()))
}
pub fn device(seed: &[u8], code: &str) -> Result<Device> {
    ensure!(seed.len() == 32, "设备标识无效");
    let id = mac(seed, &[code.as_bytes()])?.finalize().into_bytes();
    Ok(id[..12].try_into()?)
}

pub struct Keys {
    room: [u8; 32],
    cipher: Aes256Gcm,
}
impl Keys {
    pub fn new(code: &str, scope: &str) -> Result<Self> {
        ensure!(code.len() == 40 && !scope.is_empty(), "配对码无效");
        let decoded = URL_SAFE_NO_PAD.decode(code)?;
        let (seed, tag) = decoded.split_at_checked(24).context("配对码不完整")?;
        mac(seed, &[b"verify-v1", scope.as_bytes()])?.verify_truncated_left(tag)?;
        let mut material = [0; 64];
        Hkdf::<Sha256>::new(Some(scope.as_bytes()), seed)
            .expand(b"CodexDetective/sync/v1", &mut material)
            .map_err(|_| anyhow::anyhow!("无法创建配对"))?;
        Ok(Self {
            room: material[..32].try_into()?,
            cipher: Aes256Gcm::new_from_slice(&material[32..])?,
        })
    }

    pub fn packet(
        &self,
        device: &Device,
        marker: &Marker,
        record: Option<&Record>,
    ) -> Result<Vec<u8>> {
        let mut packet = Vec::with_capacity(160);
        packet.push(1);
        packet.extend(self.room);
        packet.extend(device);
        packet.extend(marker);
        if let Some(record) = record {
            let nonce = Nonce::from(random::<12>()?);
            let plain = record.encode()?;
            let message = self
                .cipher
                .encrypt(
                    &nonce,
                    Payload {
                        msg: &plain,
                        aad: device,
                    },
                )
                .map_err(|_| anyhow::anyhow!("未能加密同步数据"))?;
            packet.extend_from_slice(&nonce);
            packet.extend(message);
        }
        Ok(packet)
    }

    fn open(&self, mut peers: &[u8], own: &Device, now: i64) -> Result<Vec<Record>> {
        let mut records = BTreeMap::new();
        while !peers.is_empty() {
            let id = take::<12>(&mut peers)?;
            let [length] = take::<1>(&mut peers)?;
            ensure!(
                records.len() < 8
                    && id != *own
                    && !records.contains_key(&id)
                    && (32..=192).contains(&length),
                "同步设备列表无效"
            );
            let (mut packet, rest) = peers
                .split_at_checked(length as usize)
                .context("同步数据不完整")?;
            let nonce = Nonce::from(take::<12>(&mut packet)?);
            let raw = self
                .cipher
                .decrypt(
                    &nonce,
                    Payload {
                        msg: packet,
                        aad: &id,
                    },
                )
                .map_err(|_| anyhow::anyhow!("同步数据未通过验证"))?;
            let snapshot = Record::decode(&raw)?;
            ensure!(i64::from(snapshot.at) <= now + 120, "设备时间超出范围");
            records.insert(id, snapshot);
            peers = rest;
        }
        Ok(records.into_values().collect())
    }
    pub fn reply(&self, mut data: &[u8], id: &Device, seen: Marker, now: i64) -> Result<Reply> {
        ensure!(data.len() <= 20480, "同步响应过大");
        let marker = take(&mut data)?;
        let [stored] = take(&mut data)?;
        let size = u16::from_be_bytes(take(&mut data)?) as usize;
        ensure!(stored <= 1 && (1..=16384).contains(&size), "同步响应头无效");
        let (bulletin, others) = data.split_at_checked(size).context("预告数据不完整")?;
        let bulletin = if bulletin.starts_with(&[0x1f, 0x8b]) {
            super::http::unzip(bulletin, 16_384)?
        } else {
            bulletin.to_vec()
        };
        let records = if marker != seen {
            Some(self.open(others, id, now)?)
        } else {
            ensure!(others.is_empty(), "重复的同步版本附带新内容");
            None
        };
        Ok(Reply {
            marker,
            stored: stored == 1,
            bulletin,
            records,
        })
    }
}
pub struct Reply {
    pub marker: Marker,
    pub stored: bool,
    pub bulletin: Vec<u8>,
    pub records: Option<Vec<Record>>,
}

fn take<const N: usize>(data: &mut &[u8]) -> Result<[u8; N]> {
    let (bytes, rest) = data.split_at_checked(N).context("同步快照不完整")?;
    *data = rest;
    Ok(bytes.try_into()?)
}
#[derive(PartialEq, Clone, Copy, Debug, Default)]
pub struct Record {
    pub day: u32,
    pub batches: u32,
    pub output: u64,
    pub at: u32,
    pub short: Option<(f64, u32)>,
    pub week: Option<(f64, u32)>,
    pub balance: Option<f64>,
}

fn put_number(out: &mut Vec<u8>, v: Option<f64>, wide: bool) {
    let missing = if wide { 65535 } else { 255 };
    let (tag, exact) = match v {
        None => (missing, None),
        Some(n) if n.fract() == 0. && n < (missing - 1) as f64 => (n as u16, None),
        Some(n) => (missing - 1, Some(n)),
    };
    if wide {
        out.extend(tag.to_be_bytes())
    } else {
        out.push(tag as u8)
    }
    if let Some(n) = exact {
        out.extend(n.to_be_bytes())
    }
}
fn number(data: &mut &[u8], wide: bool) -> Result<Option<f64>> {
    let (tag, missing) = if wide {
        (u16::from_be_bytes(take(data)?), 65535)
    } else {
        (u16::from(take::<1>(data)?[0]), 255)
    };
    Ok(if tag == missing {
        None
    } else if tag == missing - 1 {
        Some(f64::from_be_bytes(take(data)?))
    } else {
        Some(tag.into())
    })
}
fn parse_window(data: &mut &[u8], at: u32, week: bool) -> Result<Option<(f64, u32)>> {
    let used = number(data, false)?;
    let seconds = if week {
        let [a, b, c] = take(data)?;
        u32::from_be_bytes([0, a, b, c])
    } else {
        u32::from(u16::from_be_bytes(take(data)?))
    };
    ensure!(used.is_some() == (seconds > 0), "额度重置时间缺失");
    let reset = at.checked_add(seconds).context("额度重置时间超出范围")?;
    Ok(used.map(|u| (u, reset)))
}

impl Record {
    fn validate(&self) -> Result<()> {
        ensure!(
            self.at > 0
                && self
                    .balance
                    .is_none_or(|n| (0.0..=(1_u64 << 53) as f64).contains(&n)),
            "余额或时间无效"
        );
        for (item, limit) in [(self.short, 1 << 16), (self.week, 1 << 24)] {
            if let Some((used, reset)) = item {
                ensure!(
                    (0.0..=100.).contains(&used) && reset > self.at && reset - self.at < limit,
                    "额度窗口无效"
                );
            }
        }
        Ok(())
    }
    pub fn changed(&self, old: Option<Self>) -> bool {
        old.is_none_or(|last| {
            Self {
                at: last.at,
                ..*self
            } != last
        })
    }
    fn encode(&self) -> Result<Vec<u8>> {
        self.validate()?;
        let mut out = Vec::with_capacity(56);
        out.extend(self.day.to_be_bytes());
        out.extend(self.batches.to_be_bytes());
        out.extend(self.output.to_be_bytes());
        out.push(31);
        out.extend(self.at.to_be_bytes());
        for (item, width) in [(self.short, 2), (self.week, 3)] {
            put_number(&mut out, item.map(|w| w.0), false);
            let seconds = item.map_or(0, |w| w.1 - self.at);
            out.extend_from_slice(&seconds.to_be_bytes()[4 - width..]);
        }
        put_number(&mut out, self.balance, true);
        Ok(out)
    }
    fn decode(mut data: &[u8]) -> Result<Self> {
        let day = u32::from_be_bytes(take(&mut data)?);
        let batches = u32::from_be_bytes(take(&mut data)?);
        let output = u64::from_be_bytes(take(&mut data)?);
        ensure!(take::<1>(&mut data)? == [31], "需要完整额度快照");
        let at = u32::from_be_bytes(take(&mut data)?);
        let record = Self {
            day,
            batches,
            output,
            at,
            short: parse_window(&mut data, at, false)?,
            week: parse_window(&mut data, at, true)?,
            balance: number(&mut data, true)?,
        };
        ensure!(data.is_empty(), "额度包含未识别字段");
        record.validate()?;
        Ok(record)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    // Synthetic fixture produced with device_sync.py and quota_wire.py.
    const CODE: &str = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXs8sLpJNG";
    fn fixture() -> Record {
        Record {
            day: 1799971200,
            batches: 11,
            output: 4321,
            at: 1800000000,
            short: Some((1.25, 1800018000)),
            week: Some((57., 1800604800)),
            balance: Some(90000.5),
        }
    }
    fn bytes(raw: &str) -> Vec<u8> {
        (0..raw.len())
            .step_by(2)
            .map(|n| u8::from_str_radix(&raw[n..n + 2], 16).unwrap())
            .collect()
    }
    #[test]
    fn reads_legacy_encrypted_device_and_writes_identical_full_quota() -> Result<()> {
        let keys = Keys::new(CODE, "synthetic")?;
        assert_eq!(
            keys.room.to_vec(),
            bytes("4c2bd1d5b810b3c3433d94166a256fbb5da0807ff7a3339f48ce776b45eeda2b")
        );
        let entry = bytes(
            "7676767676767676767676764a6e6e6e6e6e6e6e6e6e6e6e6e38fcabddcfa53e09fb4e5386754d48f0aaee2a92a372d6267dc7ea3632d645fd74f34aa41d4949e9cf27025aad04cf115f3ecc0d7180435f30c8c46207be",
        );
        assert_eq!(keys.open(&entry, &[0; 12], 1800000000)?, [fixture()]);
        assert_eq!(
            fixture().encode()?[16..],
            bytes("1f6b49d200fe3ff4000000000000465039093a80fffe40f5f90800000000")
        );
        assert!(Keys::new(CODE, "other").is_err());
        assert!(keys.open(&entry, &[b'v'; 12], 1800000000).is_err());
        assert!(
            keys.open(&[&entry[..], &entry[..]].concat(), &[0; 12], 1800000000)
                .is_err()
        );
        Ok(())
    }
    #[test]
    fn unchanged_quota_sends_only_header_and_incomplete_data_never_displays() -> Result<()> {
        let keys = Keys::new(&invite("user")?, "user")?;
        let r = fixture();
        assert!(!Record { at: r.at + 1, ..r }.changed(Some(r)));
        assert_eq!(keys.packet(&[0; 12], &[0; 8], None)?.len(), 53);
        let full = r.encode()?;
        for i in 0..full.len() {
            assert!(Record::decode(&full[..i]).is_err())
        }
        for balance in [None, Some(0.), Some(65534.), Some(99.99)] {
            let r = Record {
                balance,
                at: r.at,
                ..Record::default()
            };
            assert_eq!(Record::decode(&r.encode()?)?, r);
        }
        Ok(())
    }
}
