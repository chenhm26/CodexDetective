//! A read-only public board until the user saves a specific sharing level.
use super::http::{Route, Transport};
use crate::{
    bridge::hex,
    files::{read_small, save},
    peaks::{
        FAMILIES,
        periods::{self, Calendar, DAY},
    },
    session::text,
    token,
};
use anyhow::{Context, Result, ensure};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    fs,
    path::{Path, PathBuf},
    sync::Arc,
    time::{Duration, Instant},
};

#[derive(Clone, PartialEq, Default)]
struct Scores {
    speed: u64,
    sessions: u64,
    single: u64,
    groups: BTreeMap<&'static str, u64>,
}
impl Scores {
    fn read(peaks: &Value) -> Option<Self> {
        if peaks["storageError"] == true {
            return None;
        }
        let single = if peaks["singleError"] == true {
            0
        } else {
            peaks["single"].as_u64().unwrap_or_default()
        };
        let mut me = Self {
            speed: peaks["speed"].as_u64()?,
            sessions: peaks["sessions"].as_u64()?,
            single,
            ..Self::default()
        };
        for model in peaks["byModel"].as_array().into_iter().flatten() {
            if let Some(group) = FAMILIES.into_iter().find(|&s| s == text(model, "family"))
                && let Some(score) = model["speed"].as_u64().filter(|n| *n > 0 && *n <= single)
            {
                let record = me.groups.entry(group).or_default();
                *record = (*record).max(score);
            }
        }
        Some(me)
    }
    fn share(&self, m: &Member) -> Self {
        Self {
            speed: self.speed,
            sessions: self.sessions,
            single: if m.single { self.single } else { 0 },
            groups: if m.single && m.families {
                self.groups.clone()
            } else {
                BTreeMap::new()
            },
        }
    }
    fn write(&self, packet: &mut Value, m: &Member) {
        packet["speed"] = json!(self.speed);
        packet["sessions"] = json!(self.sessions);
        if m.single {
            packet["single"] = json!(self.single)
        }
        if m.families {
            packet["families"] = json!(self.groups)
        }
    }

    fn eligible(&self) -> bool {
        (1..=10_000).contains(&self.sessions)
            && self.speed <= 10_000_000
            && self.single <= 10_000_000
    }
}

#[derive(Serialize, Deserialize, Clone, PartialEq)]
#[serde(deny_unknown_fields)]
struct Member {
    token: String,
    remove: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    single: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    families: bool,
}
impl Member {
    fn read(path: &Path) -> Result<Option<Self>> {
        if !path.try_exists()? {
            return Ok(None);
        }
        let v: Value = serde_json::from_slice(&read_small(path, 4096)?)?;
        let member: Self = serde_json::from_value(v.clone())?;
        ensure!(
            hex(&member.token, 64) && (!member.families || member.single) && json!(member) == v,
            "参榜设置无效"
        );
        Ok(Some(member))
    }
}

struct PeriodState {
    choice: String,
    range: (i64, i64),
    records: Arc<Calendar>,
    recent: Vec<(i64, Scores)>,
    today: i64,
    consent: PathBuf,
    sharing: bool,
    unavailable: bool,
    sent: Vec<Value>,
    invalid: bool,
}
impl PeriodState {
    fn new(profile: &Path, member: Option<&Member>) -> Self {
        let consent = profile.join("period-sharing.txt");
        let sharing = member.is_some_and(|m| {
            !m.remove
                && read_small(&consent, 64).is_ok_and(|v| v == crate::digest(&m.token).as_bytes())
        });
        Self {
            choice: "all".into(),
            range: (0, 0),
            records: Arc::default(),
            recent: Vec::new(),
            consent,
            sharing,
            today: 0,
            unavailable: false,
            sent: Vec::new(),
            invalid: false,
        }
    }
    fn batch(&self, m: &Member) -> Vec<Value> {
        if !self.sharing || m.remove || self.records.failed {
            return vec![];
        }
        self.recent
            .iter()
            .map(|(at, scores)| {
                let mut day = json!({"at":at});
                scores.write(&mut day, m);
                day
            })
            .collect()
    }
}

pub struct Board {
    periods: PeriodState,
    path: PathBuf,
    member: Option<Member>,
    current: Scores,
    sent: Scores,
    next: Option<Instant>,
    refresh: bool,
    busy: bool,
    offline: bool,
    checked: Option<i64>,
    board: Value,
    error: &'static str,
}
pub struct Submission {
    member: Option<Member>,
    scores: Scores,
    packet: Value,
    choice: String,
    range: (i64, i64),
    sharing: bool,
    days: Vec<Value>,
    batch: Vec<Value>,
}

impl Board {
    pub fn new(profile: &Path) -> Self {
        let path = profile.join("peak-sharing.json");
        let member = Member::read(&path);
        let error = if member.is_ok() {
            ""
        } else {
            "无法读取参榜设置，已暂停上传。请检查本机数据目录后重启。"
        };
        let member = member.unwrap_or_default();
        Self {
            periods: PeriodState::new(profile, member.as_ref()),
            path,
            member,
            current: Scores::default(),
            sent: Scores::default(),
            next: None,
            refresh: false,
            busy: false,
            offline: false,
            checked: None,
            board: Value::Null,
            error,
        }
    }
    pub fn observe(&mut self, peaks: &Value) -> bool {
        if let Some(scores) = Scores::read(peaks)
            && self.current != scores
        {
            self.current = scores;
            return self.member.is_some();
        }
        false
    }
    pub fn observe_calendar(&mut self, records: Arc<Calendar>, at: i64) -> bool {
        let p = &mut self.periods;
        let today = at.div_euclid(DAY) * DAY;
        if Arc::ptr_eq(&p.records, &records) && p.today == today {
            return false;
        }
        p.records = records;
        p.today = today;
        // Project once per new snapshot. Status polling does not need to
        // rebuild or sort seven lists of local model aliases.
        p.invalid = false;
        p.recent.clear();
        for (day, info) in p.records.days(today) {
            match Scores::read(&info).filter(Scores::eligible) {
                Some(scores) => p.recent.push((day, scores)),
                None => p.invalid = true,
            }
        }
        p.sharing
    }
    fn pending(&self) -> bool {
        self.refresh
            || self.member.as_ref().is_some_and(|m| {
                if m.remove {
                    return true;
                }
                let authorized = self.current.share(m);
                authorized.eligible()
                    && (authorized != self.sent
                        || (self.periods.sharing
                            && !self.periods.unavailable
                            && !self.periods.records.failed
                            && self
                                .periods
                                .batch(m)
                                .iter()
                                .any(|d| !self.periods.sent.contains(d))))
            })
    }
    fn change(&mut self, member: Member) {
        if serde_json::to_vec(&member)
            .map_err(anyhow::Error::from)
            .and_then(|bytes| save(&self.path, &bytes))
            .is_err()
        {
            if !member.remove {
                self.error = "无法保存参榜设置，未上传。请检查目录权限并重启。";
                return;
            }
            self.error = "退出选择未保存，本次已暂停上传。请检查目录权限。";
        }
        if member.remove {
            self.periods.sharing = false;
            self.board = Value::Null;
        }
        self.member = Some(member);
        self.offline = false;
        self.refresh = true;
        self.next = None;
    }
    pub fn control(&mut self, op: &str) -> Value {
        self.control_at(op, super::now())
    }
    fn control_at(&mut self, op: &str, at: i64) -> Value {
        let choice = if periods::allowed(op) {
            op
        } else {
            self.periods.choice.as_str()
        };
        let range = periods::bounds(choice, at).unwrap_or_default();
        if self.periods.choice != choice || range != self.periods.range {
            self.periods.choice = choice.to_owned();
            self.periods.range = range;
            self.board = Value::Null;
            self.checked = None;
            self.offline = false;
            self.periods.unavailable = false;
            self.refresh = true;
            self.next = None;
        }
        match (op, self.member.clone()) {
            ("refresh", _) => {
                self.next = None;
                self.refresh = true;
            }
            ("joinPeriods", Some(m))
                if !m.remove
                    && self.error.is_empty()
                    && !self.periods.sharing
                    && self.periods.choice != "all"
                    && !self.periods.unavailable
                    && self.board.is_object()
                    && !self.periods.records.failed
                    && !self.offline =>
            {
                match save(&self.periods.consent, crate::digest(&m.token).as_bytes()) {
                    Ok(()) => {
                        self.periods.sharing = true;
                        self.refresh = true;
                        self.next = None;
                    }
                    Err(_) => {
                        self.error = "无法保存周期榜授权，未上传周期成绩。请检查目录权限后重启。"
                    }
                }
            }
            ("leave", Some(m)) if !m.remove => self.change(Member {
                token: m.token,
                remove: true,
                single: false,
                families: false,
            }),
            ("join" | "joinAll", None) if self.error.is_empty() => {
                if let (Ok(a), Ok(b)) = (token(), token()) {
                    self.change(Member {
                        token: a + &b,
                        remove: false,
                        single: op == "joinAll",
                        families: false,
                    })
                } else {
                    self.error = "无法生成参榜编号，请稍后重试。"
                }
            }
            ("joinAll", Some(m)) if self.error.is_empty() && !m.remove && !m.single => {
                self.change(Member { single: true, ..m })
            }
            ("joinModels", Some(m))
                if self.error.is_empty()
                    && !m.remove
                    && m.single
                    && !m.families
                    && self.board["families"].is_object() =>
            {
                self.change(Member {
                    families: true,
                    ..m
                })
            }
            _ => {}
        }
        let state = if self.busy {
            "busy"
        } else if self.offline {
            "offline"
        } else if self.pending() {
            "waiting"
        } else {
            "ready"
        };
        let me = self.member.as_ref();
        let p = &self.periods;
        let eligible = me.map_or_else(
            || self.current.eligible(),
            |m| self.current.share(m).eligible(),
        );
        let local = (p.choice != "all").then(|| p.records.view(&p.choice, at));
        json!({"state":state,"joined":me.is_some_and(|m|!m.remove),"removing":me.is_some_and(|m|m.remove),
            "period":p.choice,"start":p.range.0,"end":p.range.1,"local":local,
            "sharingPeriods":p.sharing,"unsupported":p.unavailable,"periodError":p.records.failed,
            "periodLimit":p.invalid,"scoreLimit":self.current.sessions > 0 && !eligible,
            "sharingSingle":me.is_some_and(|m|m.single),"sharingModels":me.is_some_and(|m|m.families),
            "checked":self.checked,"board":self.board,"error":self.error})
    }
    pub fn delay(&self) -> Option<Duration> {
        self.pending().then(|| {
            self.next.map_or(Duration::ZERO, |at| {
                at.saturating_duration_since(Instant::now())
            })
        })
    }
    pub fn prepare(&mut self, now: Instant) -> Option<Submission> {
        if self.busy || !self.pending() || self.next.is_some_and(|t| now < t) {
            return None;
        }
        self.busy = true;
        self.refresh = false;
        let mut packet = Value::Null;
        let mut scores = Scores::default();
        let mut days = vec![];
        if let Some(m) = &self.member {
            scores = self.current.share(m);
            if m.remove {
                packet = json!({"token":m.token,"remove":true})
            } else if scores.eligible() {
                packet = json!({"token":m.token});
                scores.write(&mut packet, m);
                days = self.periods.batch(m);
            }
        }
        let batch = days
            .iter()
            .filter(|d| !self.periods.sent.contains(d))
            .cloned()
            .collect();
        Some(Submission {
            choice: self.periods.choice.clone(),
            range: self.periods.range,
            sharing: self.periods.sharing,
            days,
            batch,
            member: self.member.clone(),
            scores,
            packet,
        })
    }
    pub fn finish(&mut self, job: Submission, response: Result<Value>, now: i64) {
        self.busy = false;
        if job.member != self.member
            || job.sharing != self.periods.sharing
            || job.choice != self.periods.choice
            || job.range != self.periods.range
        {
            return;
        }
        self.next = Some(Instant::now() + Duration::from_secs(60));
        self.offline = response.is_err();
        if let Ok(data) = response {
            self.periods.unavailable = data.get("legacy").is_some();
            if !self.periods.unavailable {
                self.periods.sent = job.days;
            }
            self.board = if self.periods.unavailable {
                if job.choice == "all" {
                    data["legacy"].clone()
                } else {
                    Value::Null
                }
            } else if let Some(board) = data.get("board") {
                board.clone()
            } else if job.choice == "all" {
                data
            } else {
                Value::Null
            };
            self.checked = Some(now);
            if self.member.as_ref().is_some_and(|m| m.remove) {
                if let Err(e) = fs::remove_file(&self.periods.consent)
                    && e.kind() != std::io::ErrorKind::NotFound
                {
                    self.error = "已撤榜，正在重试清理本机周期授权。";
                    return;
                }
                if let Err(e) = fs::remove_file(&self.path)
                    && e.kind() != std::io::ErrorKind::NotFound
                {
                    self.error = "已撤下成绩，正在重试清理本机参榜设置。";
                    return;
                }
                self.member = None;
                self.sent = Scores::default();
                self.periods.sent.clear();
                self.error = "";
                if self.periods.choice != "all" {
                    // The v3 withdrawal receipt is for the lifetime table.
                    self.refresh = true;
                    self.next = None;
                }
            } else if self.member.is_some() {
                self.sent = job.scores
            }
        }
    }
}

fn entry(data: &Value) -> bool {
    data.as_object().is_some_and(|row| {
        row.len() == 3
            && ["rank", "score", "number"].iter().all(|key| {
                data[*key]
                    .as_u64()
                    .is_some_and(|n| (1..1 << 53).contains(&n))
            })
    })
}
fn check_result(board: &Value, minimum: u64, participating: bool) -> Result<()> {
    ensure!(
        board.as_object().is_some_and(|o| o.len() == 2)
            && board.get("mine").is_some()
            && board["top"]
                .as_array()
                .is_some_and(|top| top.len() <= 20 && top.iter().all(entry)),
        "榜单无效"
    );
    let mine = &board["mine"];
    ensure!(
        mine.is_null() || (participating && entry(mine)),
        "本人排名无效"
    );
    ensure!(
        mine["score"].as_u64().unwrap_or_default() >= minimum,
        "服务器未确认成绩"
    );
    Ok(())
}
impl Submission {
    pub fn send(&self, client: &impl Transport) -> Result<Value> {
        if self.packet["remove"] != true && (self.choice != "all" || !self.batch.is_empty()) {
            let mut body = json!({"period":self.choice});
            if !self.packet.is_null() {
                body["entry"] = self.packet.clone()
            }
            if !self.batch.is_empty() {
                body["days"] = json!(self.batch)
            }
            let bytes = serde_json::to_vec(&body)?;
            ensure!(bytes.len() <= 4096, "周期成绩过大");
            match client.request(Route::CalendarBoard, Some(&bytes), None) {
                Ok(raw) => return self.calendar_response(&raw),
                Err(e)
                    if matches!(
                        e.downcast_ref::<ureq::Error>(),
                        Some(ureq::Error::StatusCode(400 | 404 | 405))
                    ) =>
                {
                    // Reconstruct the original request without a single dated field.
                    let legacy = if self.choice == "all" || !self.packet.is_null() {
                        self.legacy(client)?
                    } else {
                        Value::Null
                    };
                    return Ok(json!({"legacy":legacy}));
                }
                Err(e) => return Err(e),
            }
        }
        self.legacy(client)
    }
    fn calendar_response(&self, raw: &[u8]) -> Result<Value> {
        let data: Value = serde_json::from_slice(raw)?;
        let days = self
            .batch
            .iter()
            .map(|d| d["at"].clone())
            .collect::<Vec<_>>();
        ensure!(
            data.as_object().is_some_and(|v| v.len() == 5)
                && data["period"] == self.choice
                && data["start"] == self.range.0
                && data["end"] == self.range.1
                && data["days"] == json!(days),
            "周期或日期确认无效"
        );
        let mut minimum = json!({});
        if self.choice == "all" {
            minimum = self.packet.clone();
        } else {
            for day in &self.batch {
                let at = day["at"].as_i64().context("缺少日期")?;
                if at < self.range.0 || at >= self.range.1 {
                    continue;
                }
                for key in ["speed", "sessions", "single"] {
                    if day[key].as_u64() > minimum[key].as_u64() {
                        minimum[key] = day[key].clone()
                    }
                }
                for (key, score) in day["families"].as_object().into_iter().flatten() {
                    if score.as_u64() > minimum["families"][key].as_u64() {
                        minimum["families"][key] = score.clone()
                    }
                }
            }
        }
        ensure!(data["board"]["families"].is_object(), "缺少周期系列榜");
        validate_board(&data["board"], &minimum, !self.packet.is_null())?;
        Ok(data)
    }
    fn legacy(&self, client: &impl Transport) -> Result<Value> {
        let packet = &self.packet;
        let body = (!packet.is_null())
            .then(|| serde_json::to_vec(packet))
            .transpose()?;
        let response = client.request(Route::Board, body.as_deref(), None);
        let raw = match response {
            Err(e)
                if packet.get("families").is_none()
                    && matches!(
                        e.downcast_ref::<ureq::Error>(),
                        Some(ureq::Error::StatusCode(400 | 404 | 405))
                    ) =>
            {
                client.request(Route::PreviousBoard, body.as_deref(), None)?
            }
            other => other?,
        };
        let data: Value = serde_json::from_slice(&raw)?;
        let participating = !packet.is_null() && packet["remove"] != true;
        validate_board(&data, packet, participating)?;
        Ok(data)
    }
}

fn validate_board(data: &Value, packet: &Value, participating: bool) -> Result<()> {
    let families = data.get("families");
    ensure!(
        data.as_object()
            .is_some_and(|v| v.len() == 3 + usize::from(families.is_some())),
        "榜单含其他内容"
    );
    for name in ["speed", "sessions", "single"] {
        check_result(
            &data[name],
            packet[name].as_u64().unwrap_or_default(),
            participating,
        )?;
    }
    if let Some(groups) = families {
        let result = groups.as_object().context("缺少模型系列榜单")?;
        for (name, board) in result {
            ensure!(FAMILIES.contains(&name.as_str()), "模型系列未知");
            check_result(
                board,
                packet["families"][name].as_u64().unwrap_or_default(),
                participating,
            )?;
        }
    }
    if let Some(sent) = packet.get("families") {
        ensure!(
            families.is_some()
                && sent
                    .as_object()
                    .is_some_and(|v| v.keys().all(|k| data["families"].get(k).is_some())),
            "模型系列成绩未确认"
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn sample() -> Value {
        json!({"speed":50,"sessions":2,"single":40,"singleModel":"not-public","singleKey":"not-public",
            "byModel":[{"family":"gpt","speed":30,"model":"not-public"},{"family":"unsupported","speed":10},{"family":"gpt","speed":40},{"family":"kimi","speed":90}]})
    }
    #[test]
    fn day_picker_reads_a_new_window_without_enrolling_the_member() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let mut board = Board::new(dir.path());
        board.observe(&sample());
        let status = board.control("day");
        assert_eq!(status["period"], "day");
        assert!(status["board"].is_null());
        assert_eq!(status["joined"], false);
        assert!(board.prepare(Instant::now()).is_some());
        Ok(())
    }
    fn board() -> Value {
        let v = json!({"top":[],"mine":null});
        json!({"speed":v,"sessions":v,"single":v,"families":{}})
    }
    #[test]
    fn local_scores_never_enable_upload_and_opt_in_is_incremental() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let mut rank = Board::new(dir.path());
        let now = Instant::now();
        assert!(!rank.observe(&sample()));
        assert!(rank.prepare(now).is_none());
        rank.control("refresh");
        let public = rank.prepare(now).unwrap();
        assert!(public.packet.is_null());
        rank.finish(public, Ok(board()), 1);
        assert_eq!(rank.control("join")["sharingSingle"], false);
        let mut rank = Board::new(dir.path());
        rank.observe(&sample());
        let basic = rank.prepare(now).unwrap();
        assert!(basic.packet.get("single").is_none());
        assert!(basic.packet.get("families").is_none());
        rank.finish(basic, Ok(board()), 2);
        rank.control("joinAll");
        let single = rank.prepare(now).unwrap();
        assert_eq!(single.packet["single"], 40);
        assert!(single.packet.get("families").is_none());
        rank.finish(single, Ok(board()), 3);
        rank.control("joinModels");
        let grouped = rank.prepare(now).unwrap();
        assert_eq!(grouped.packet["families"], json!({"gpt":40}));
        assert!(!grouped.packet.to_string().contains("not-public"));
        assert!(rank.control("leave").get("token").is_none());
        rank.finish(grouped, Ok(board()), 4);
        let revoke = rank.prepare(now).unwrap();
        assert_eq!(
            revoke.packet,
            json!({"token":revoke.packet["token"],"remove":true})
        );
        rank.finish(revoke, Ok(board()), 5);
        assert!(!dir.path().join("peak-sharing.json").exists());
        assert!(rank.prepare(now).is_none());
        Ok(())
    }
    const MIDNIGHT: i64 = 1_735_689_600;

    fn observe(rank: &mut Board, path: &Path, at: i64, rate: u64) {
        let mut peaks = crate::peaks::Peaks::new(path);
        let mut row = [json!({"key":"never-public","rate":rate,"minute_tokens":rate*60})];
        rank.observe(&peaks.observe(&mut row, 1, Default::default(), at as f64));
        rank.observe_calendar(peaks.periods.snapshot(), at);
    }

    fn opt_in(rank: &mut Board, at: i64) {
        rank.control_at("joinAll", at);
        rank.control_at("day", at);
        assert_eq!(rank.control_at("joinPeriods", at)["sharingPeriods"], false);
        let lookup = rank.prepare(Instant::now()).unwrap();
        assert!(lookup.batch.is_empty());
        rank.finish(lookup, Ok(json!({"board":board()})), at);
        assert_eq!(rank.control_at("joinPeriods", at)["sharingPeriods"], true);
    }

    #[test]
    fn offline_across_new_year_replays_the_original_dates_only_until_withdrawal() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let at = MIDNIGHT - 2;
        let mut rank = Board::new(dir.path());
        observe(&mut rank, dir.path(), at, 100);
        opt_in(&mut rank, at);
        let offline = rank.prepare(Instant::now()).unwrap();
        rank.finish(offline, Err(anyhow::anyhow!("offline")), at);
        let mut reopened = Board::new(dir.path());
        observe(&mut reopened, dir.path(), MIDNIGHT, 2);
        let today = reopened.control_at("day", MIDNIGHT);
        assert_eq!(today["local"]["single"], 20);
        let job = reopened.prepare(Instant::now()).unwrap();
        assert_eq!(job.packet["single"], 1000);
        assert_eq!(
            job.batch,
            vec![
                json!({"at":MIDNIGHT-DAY,"sessions":1,"speed":1000,"single":1000}),
                json!({"at":MIDNIGHT,"sessions":1,"speed":20,"single":20})
            ]
        );
        let mut response = json!({"period":"day","start":MIDNIGHT,"end":MIDNIGHT+DAY,"days":[MIDNIGHT-DAY,MIDNIGHT],"board":board()});
        assert!(
            job.calendar_response(&serde_json::to_vec(&response)?)
                .is_err()
        );
        for (key, score) in [("sessions", 1), ("speed", 20), ("single", 20)] {
            response["board"][key]["mine"] = json!({"rank":1,"score":score,"number":1});
        }
        job.calendar_response(&serde_json::to_vec(&response)?)?;
        response["days"] = json!([MIDNIGHT]);
        assert!(
            job.calendar_response(&serde_json::to_vec(&response)?)
                .is_err()
        );
        reopened.control_at("leave", MIDNIGHT);
        reopened.finish(job, Ok(response), MIDNIGHT);
        let remove = reopened.prepare(Instant::now()).unwrap();
        assert_eq!(remove.packet["remove"], true);
        assert!(remove.batch.is_empty());
        reopened.finish(remove, Ok(board()), MIDNIGHT);
        let public = reopened.prepare(Instant::now()).unwrap();
        assert_eq!(public.choice, "day");
        assert!(public.packet.is_null());
        assert!(!dir.path().join("period-sharing.txt").exists());
        assert!(!dir.path().join("peak-sharing.json").exists());
        assert_eq!(
            Board::new(dir.path()).control_at("status", MIDNIGHT)["joined"],
            false
        );
        Ok(())
    }

    #[test]
    fn expiring_a_day_does_not_start_an_endless_background_refresh() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let mut rank = Board::new(dir.path());
        observe(&mut rank, dir.path(), MIDNIGHT, 100);
        opt_in(&mut rank, MIDNIGHT);
        rank.control_at("all", MIDNIGHT);
        let job = rank.prepare(Instant::now()).unwrap();
        rank.finish(job, Ok(json!({"board":board()})), MIDNIGHT);
        let later = MIDNIGHT + 7 * DAY;
        let mut peaks = crate::peaks::Peaks::new(dir.path());
        peaks.observe(&mut [], 0, Default::default(), later as f64);
        rank.observe_calendar(peaks.periods.snapshot(), later);
        if let Some(job) = rank.prepare(Instant::now() + Duration::from_secs(61)) {
            assert!(job.batch.is_empty());
            rank.finish(job, Ok(board()), later);
        }
        assert!(rank.delay().is_none());
        Ok(())
    }

    #[test]
    fn a_different_or_legacy_member_does_not_inherit_the_previous_period_permission() -> Result<()>
    {
        let dir = tempfile::tempdir()?;
        let mut rank = Board::new(dir.path());
        observe(&mut rank, dir.path(), MIDNIGHT, 100);
        opt_in(&mut rank, MIDNIGHT);
        let next = json!({"token":"b".repeat(64),"remove":false});
        fs::write(
            dir.path().join("peak-sharing.json"),
            serde_json::to_vec(&next)?,
        )?;
        let mut next = Board::new(dir.path());
        observe(&mut next, dir.path(), MIDNIGHT, 1);
        let view = next.control_at("day", MIDNIGHT);
        assert_eq!(view["sharingPeriods"], false);
        let job = next.prepare(Instant::now()).unwrap();
        assert!(job.batch.is_empty());
        assert!(job.packet.get("single").is_none());
        Ok(())
    }

    #[test]
    fn a_day_that_cannot_be_saved_does_not_leave_the_device() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let mut rank = Board::new(dir.path());
        observe(&mut rank, dir.path(), MIDNIGHT, 100);
        opt_in(&mut rank, MIDNIGHT);
        let path = dir.path().join("period-peaks.json");
        fs::remove_file(&path)?;
        fs::create_dir(&path)?;
        let mut recovered = Board::new(dir.path());
        observe(&mut recovered, dir.path(), MIDNIGHT, 200);
        assert_eq!(recovered.control_at("day", MIDNIGHT)["periodError"], true);
        let job = recovered.prepare(Instant::now()).unwrap();
        assert!(job.batch.is_empty());
        assert_eq!(job.packet["single"], 2000);
        Ok(())
    }
    #[test]
    fn a_local_high_outside_the_wire_limit_does_not_retry_or_block_withdrawal() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let mut rank = Board::new(dir.path());
        let mut input = sample();
        input["speed"] = json!(10_000_001);
        rank.observe(&input);
        let status = rank.control_at("joinAll", MIDNIGHT);
        assert_eq!(status["scoreLimit"], true);
        let public = rank.prepare(Instant::now()).unwrap();
        assert!(public.packet.is_null());
        rank.finish(public, Ok(board()), MIDNIGHT);
        assert!(rank.delay().is_none());
        rank.control_at("leave", MIDNIGHT);
        assert_eq!(rank.prepare(Instant::now()).unwrap().packet["remove"], true);
        Ok(())
    }
    struct OldService;
    impl Transport for OldService {
        fn request(
            &self,
            route: Route,
            body: Option<&[u8]>,
            activity: Option<&str>,
        ) -> Result<Vec<u8>> {
            assert!(activity.is_none());
            let data: Value = serde_json::from_slice(body.unwrap())?;
            if route == Route::CalendarBoard {
                assert_eq!(data["period"], "day");
                if data.get("entry").is_none() {
                    assert_eq!(data, json!({"period":"day"}));
                }
                return Err(ureq::Error::StatusCode(404).into());
            }
            assert_eq!(route, Route::Board);
            assert_eq!(data.as_object().unwrap().len(), 4);
            let mut response = board();
            for key in ["single", "speed", "sessions"] {
                response[key]["mine"] = json!({"rank":1,"score":data[key],"number":4});
            }
            Ok(serde_json::to_vec(&response)?)
        }
    }

    #[test]
    fn legacy_fallback_has_no_date_and_never_fills_a_period_with_lifetime_scores() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let mut rank = Board::new(dir.path());
        observe(&mut rank, dir.path(), MIDNIGHT, 1);
        for op in ["day", "joinAll"] {
            rank.control_at(op, MIDNIGHT);
            let job = rank.prepare(Instant::now()).unwrap();
            let result = job.send(&OldService);
            rank.finish(job, result, MIDNIGHT);
            let view = rank.control_at("joinPeriods", MIDNIGHT);
            assert_eq!(view["unsupported"], true);
            assert!(view["board"].is_null());
            assert_eq!(view["sharingPeriods"], false);
        }
        rank.control_at("refresh", MIDNIGHT);
        let job = rank.prepare(Instant::now()).unwrap();
        rank.control_at("month", MIDNIGHT);
        rank.finish(job, Ok(json!({"board":board()})), MIDNIGHT);
        assert!(rank.control_at("status", MIDNIGHT)["board"].is_null());
        Ok(())
    }
    struct Mock(Value);
    impl Transport for Mock {
        fn request(
            &self,
            route: Route,
            body: Option<&[u8]>,
            activity: Option<&str>,
        ) -> Result<Vec<u8>> {
            assert_eq!((route, body, activity), (Route::Board, None, None));
            Ok(serde_json::to_vec(&self.0)?)
        }
    }
    #[test]
    fn rejects_unexpected_identity_and_unrecognized_fields() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let mut rank = Board::new(dir.path());
        rank.control("refresh");
        let read = rank.prepare(Instant::now()).unwrap();
        assert_eq!(read.send(&Mock(board()))?, board());
        let mut bad = board();
        bad["speed"]["mine"] = json!({"rank":1,"score":2,"number":3});
        assert!(read.send(&Mock(bad)).is_err());
        let mut bad = board();
        bad["sessions"]["top"] = json!([{"rank":1,"score":2,"number":3,"handle":"no"}]);
        assert!(read.send(&Mock(bad)).is_err());
        Ok(())
    }
}
