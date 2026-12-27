//! Release management pushes an approved offer and collects a single decision via
//! update-probe. There is deliberately no HTTP access to offer, claim or report.
use super::*;
use crate::{
    bridge_versions::Bridges,
    update_window::{Reason, Window},
};
use serde::Serialize;
use std::{
    fs,
    io::{Read, Write},
    os::unix::fs::{DirBuilderExt, OpenOptionsExt},
    path::Path,
};
use uuid::Uuid;

const STALE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Auswahl ist nicht mehr aktuell. Bitte erneut prüfen.",
);

#[derive(Deserialize, Serialize, Clone)]
#[serde(deny_unknown_fields)]
struct Version {
    revision: String,
    version: String,
    sequence: u64,
    schema: u32,
    notes: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    bridges: Option<Box<Bridges>>,
}

#[derive(Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
struct Offer {
    offer: String,
    current: Version,
    candidate: Version,
    expires: i64,
    returnable: bool,
}

#[derive(Serialize, Deserialize)]
struct Record {
    release: Offer,
    checked_at: i64,
    phase: String,
    plan: Option<Window>,
    last_plan: Option<Window>,
    /// Why the last booking did not happen. A version before this one skips it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    reason: Option<Reason>,
}

// Only the operator can perform these operations, using the CLI inside the pod.
#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Control {
    Offer {
        release: Offer,
    },
    Claim {
        id: String,
        offer: String,
    },
    Report {
        id: String,
        offer: String,
        passed: bool,
        /// Why it did not pass. A version before this one refuses the field; the tool then reports without it.
        reason: Option<Reason>,
    },
}

fn hex(s: &str, n: usize) -> bool {
    s.len() == n && s.bytes().all(|b| b.is_ascii_hexdigit())
}
/// The commit this program was built from, set by the release build. Without it, what runs is unknown.
pub(crate) fn running() -> Option<&'static str> {
    option_env!("LUMEN_SOURCE_REVISION").filter(|r| hex(r, 40))
}
impl Offer {
    fn valid(&self, now: i64) -> bool {
        Bridges::permits(
            self.current.bridges.as_deref(),
            self.candidate.bridges.as_deref(),
        ) && hex(&self.offer, 64)
            && self.expires > now
            && (self.current.revision != self.candidate.revision
                || self.current.bridges != self.candidate.bridges)
            && self.current.sequence < self.candidate.sequence
            && self.candidate.sequence <= 9_007_199_254_740_991
            && self.current.schema <= self.candidate.schema
            && (!self.returnable || self.current.schema == self.candidate.schema)
            && [&self.current, &self.candidate].into_iter().all(|v| {
                hex(&v.revision, 40)
                    && !v.version.is_empty()
                    && v.version.len() <= 80
                    && v.notes.len() <= 8192
                    && v.schema > 0
                    && v.sequence > 0
            })
    }
}

impl Record {
    fn expire(&mut self, now: i64) -> bool {
        if self.plan.as_ref().is_some_and(|p| now >= p.end) {
            if self.phase == "waiting" {
                self.reason.get_or_insert_with(Reason::busy);
            }
            self.last_plan = self.plan.take();
            self.phase = "missed".into();
            return true;
        }
        false
    }
    /// What `running` says is installed, not what was last offered: a way back and an install by hand leave
    /// this record behind. One commit on both sides (only the bridge services change) cannot tell them apart.
    fn status(&self, now: i64, running: Option<&str>) -> Value {
        let r = &self.release;
        let running = running.filter(|_| r.current.revision != r.candidate.revision);
        let new = running == Some(r.candidate.revision.as_str());
        let old = running == Some(r.current.revision.as_str());
        let other = running.filter(|_| !new && !old);
        let phase = match self.phase.as_str() {
            _ if other.is_some() => "changed",
            "failed" => "failed",
            "installing" if new || old => "installing",
            _ if new => "complete",
            "complete" if old => "recovered",
            stored => stored,
        };
        // Gone: the way back was taken, or something else runs. The offer is used up.
        let gone = matches!(phase, "changed" | "recovered");
        let done = phase == "complete";
        let busy = phase == "installing";
        let ready = !done && !gone && !busy && phase != "failed" && r.valid(now);
        let current = match other {
            Some(o) => {
                json!({"version":o.get(..9),"revision":o,"sequence":0,"schema":0,"notes":""})
            }
            None if done || (new && !busy) => json!(r.candidate),
            None => json!(r.current),
        };
        json!({"available":true,"manager":"helm","planning":true,"renews":true,
               "phase":phase,"current":current,
               "previous":done.then_some(&r.current),"candidate":(!gone).then_some(&r.candidate),
               "downloaded":r.candidate.sequence,
               "offer":ready.then_some(&r.offer),"invalid":!done && !gone && !busy && r.expires<=now,
               "plan":self.plan.as_ref().filter(|_| !done && !gone),"last_plan":self.last_plan,"busy":busy,"reopened":busy && new,
               "checked_at":self.checked_at,"returnable":r.returnable,"mode":"download",
               "reason":self.reason.as_ref().filter(|_| matches!(phase, "waiting" | "missed" | "failed"))})
    }
    fn request(&mut self, action: Action, now: i64, running: Option<&str>) -> Result<(), ApiError> {
        match action {
            Action::Schedule {
                offer,
                start,
                confirmed: true,
            } if self.plan.is_none()
                && self.status(now, running)["offer"].as_str() == Some(&offer) =>
            {
                self.plan=Some(Window::new(Uuid::new_v4().to_string(),offer,start,now,self.release.expires)
                    .ok_or(ApiError(StatusCode::CONFLICT,"Das Zeitfenster muss in der Zukunft liegen und vor Ablauf der Version enden."))?);
                self.phase = "scheduled".into();
                self.reason = None;
            }
            Action::Cancel { id } if self.plan.as_ref().is_some_and(|p| p.id == id) => {
                self.last_plan = self.plan.take();
                self.phase = "cancelled".into();
                self.reason = None;
            }
            _ => return Err(STALE),
        }
        Ok(())
    }
}

fn control(
    record: &mut Option<Record>,
    input: Control,
    now: i64,
    idle: bool,
    running: Option<&str>,
) -> Result<Value, ApiError> {
    match input {
        Control::Offer { release } => {
            if !release.valid(now) {
                return Err(STALE);
            }
            if let Some(s) = record.as_mut() {
                if s.release.offer == release.offer {
                    if json!(s.release) != json!(release) {
                        return Err(STALE);
                    }
                    return Ok(json!({"phase":s.phase, "window":s.plan}));
                }
                // A window or a switch that what runs has overtaken holds up nothing.
                let live = s.status(now, running);
                if !live["plan"].is_null()
                    || live["busy"] == true
                    || release.candidate.sequence <= s.release.candidate.sequence
                {
                    return Err(STALE);
                }
            }
            *record = Some(Record {
                release,
                checked_at: now,
                phase: "downloaded".into(),
                plan: None,
                last_plan: None,
                reason: None,
            });
            Ok(json!({"phase":"downloaded"}))
        }
        Control::Claim { offer, id } => {
            let s = record
                .as_mut()
                .filter(|s| s.release.offer == offer)
                .ok_or(STALE)?;
            if !s
                .plan
                .as_ref()
                .is_some_and(|p| p.open(now) && p.offer == offer && p.id == id)
            {
                return Ok(json!({"phase":s.phase}));
            }
            if !idle {
                // Running work now: what was said before is over.
                (s.phase, s.reason) = ("waiting".into(), None);
                return Ok(json!({"phase":"waiting"}));
            }
            if !s.release.valid(now) {
                return Err(STALE);
            }
            s.last_plan = s.plan.take();
            s.phase = "installing".into();
            s.reason = None;
            Ok(json!({"phase":"claimed","window":s.last_plan}))
        }
        Control::Report {
            id,
            offer,
            passed,
            reason,
        } => {
            // A sentence that does not fit is left out, never the report with it.
            let reason = reason.and_then(Reason::accept).filter(|_| !passed);
            let s = record
                .as_mut()
                .filter(|s| s.release.offer == offer)
                .ok_or(STALE)?;
            if s.phase == "installing" && s.last_plan.as_ref().is_some_and(|p| p.id == id) {
                s.phase = if passed { "complete" } else { "failed" }.into();
                s.reason = reason;
            } else if let Some(reason) =
                reason.filter(|_| s.plan.as_ref().is_some_and(|p| p.id == id))
            {
                // Refused before the claim. What passes by itself keeps the booking; anything else ends it, and the
                // same offer can be booked again.
                if reason.wait {
                    s.phase = "waiting".into();
                } else {
                    s.last_plan = s.plan.take();
                    s.phase = "missed".into();
                }
                s.reason = Some(reason);
            } else {
                return Err(STALE);
            }
            Ok(json!({"phase":s.phase}))
        }
    }
}

fn root() -> Result<PathBuf, ApiError> {
    let root = std::env::var_os("LUMEN_DATA")
        .map(PathBuf::from)
        .ok_or(UNREACHABLE)?;
    if !root.is_absolute() {
        return Err(UNREACHABLE);
    }
    Ok(root.join("server-updates"))
}

// API and worker share the installation volume. Hold the lock only for the
// state transition, never during a database probe or a release operation.
fn transact(
    dir: &Path,
    change: impl FnOnce(&mut Option<Record>, i64) -> Result<Value, ApiError>,
) -> Result<Value, ApiError> {
    let io = crate::file_write::io_error;
    fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(dir)
        .map_err(io)?;
    let lock = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .open(dir.join("lock"))
        .map_err(io)?;
    lock.lock().map_err(io)?;
    let file = dir.join("status.json");
    let old = if file.try_exists().map_err(io)? {
        fs::read(&file).map_err(io)?
    } else {
        vec![]
    };
    let mut record: Option<Record> = if old.is_empty() {
        None
    } else {
        Some(serde_json::from_slice(&old).map_err(|_| UNREACHABLE)?)
    };
    let now = jiff::Timestamp::now().as_second();
    if let Some(r) = &mut record {
        r.expire(now);
    }
    let reply = change(&mut record, now)?;
    if let Some(r) = record {
        let bytes = serde_json::to_vec(&r).map_err(|_| UNREACHABLE)?;
        if bytes != old {
            let next = dir.join("status.next");
            let mut f = fs::OpenOptions::new()
                .create(true)
                .truncate(true)
                .write(true)
                .mode(0o600)
                .open(&next)
                .map_err(io)?;
            f.write_all(&bytes).map_err(io)?;
            f.sync_all().map_err(io)?;
            fs::rename(next, file).map_err(io)?;
            fs::File::open(dir).and_then(|d| d.sync_all()).map_err(io)?;
        }
    }
    Ok(reply)
}

pub(super) async fn request(action: Option<Action>) -> Result<Value, ApiError> {
    tokio::task::spawn_blocking(move || {
        let dir = root()?;
        if !dir
            .join("status.json")
            .try_exists()
            .map_err(crate::file_write::io_error)?
            && action.is_none()
        {
            return Ok(json!({"available":false,"manager":"helm"}));
        }
        transact(&dir, |state, now| {
            let s = state.as_mut().ok_or(STALE)?;
            if let Some(a) = action {
                s.request(a, now, running())?;
                Ok(json!({"accepted":true}))
            } else {
                Ok(s.status(now, running()))
            }
        })
    })
    .await
    .map_err(|_| UNREACHABLE)?
}

pub(super) async fn command() -> Result<(), Box<dyn std::error::Error>> {
    if !super::managed_installation() {
        return Err("Cluster management unavailable".into());
    }
    let input: Control = serde_json::from_reader(std::io::stdin().take(65537))?;
    let idle = if matches!(input, Control::Claim { .. }) {
        super::probe_active().await? == 0
    } else {
        false
    };
    let dir = root().map_err(|_| "Missing data directory")?;
    let response =
        transact(&dir, |s, now| control(s, input, now, idle, running())).map_err(|e| e.1)?;
    println!("{response}");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_compatible_paired_bridges_allow_a_component_release() {
        let mut plan = offer();
        plan.candidate.revision = plan.current.revision.clone();
        assert!(!plan.valid(100));
        plan.current.bridges = Some(
            serde_json::from_value(json!({
                "proton_mail":{"version":"3","storage":1,"protocol":1},
                "proton_dav":{"version":"1","storage":2,"protocol":1}
            }))
            .unwrap(),
        );
        assert!(!plan.valid(100));
        plan.candidate.bridges = plan.current.bridges.clone();
        plan.candidate.bridges.as_mut().unwrap().proton_mail.version = "4".into();
        assert!(plan.valid(100));
        plan.candidate.bridges.as_mut().unwrap().proton_dav.storage = 3;
        assert!(!plan.valid(100));
    }

    fn offer() -> Offer {
        let version = |n: u64| Version {
            revision: n.to_string().repeat(40),
            version: n.to_string(),
            notes: String::new(),
            bridges: None,
            sequence: n,
            schema: n as u32,
        };
        Offer {
            offer: "a".repeat(64),
            current: version(1),
            candidate: version(2),
            returnable: false,
            expires: 9999,
        }
    }
    #[test]
    fn only_the_manager_can_offer_and_only_one_claim_can_succeed() {
        let mut record = None;
        let pin = offer().offer;
        let schedule = || Action::Schedule {
            offer: pin.clone(),
            start: Some(120),
            confirmed: true,
        };
        assert!(serde_json::from_str::<Action>(r#"{"action":"claim","offer":"a"}"#).is_err());
        assert!(serde_json::from_str::<Action>(r#"{"action":"check","command":"x"}"#).is_err());
        assert!(
            control(
                &mut record,
                Control::Offer { release: offer() },
                100,
                true,
                None
            )
            .is_ok()
        );
        assert!(
            record
                .as_mut()
                .unwrap()
                .request(schedule(), 100, None)
                .is_ok()
        );
        assert!(
            record
                .as_mut()
                .unwrap()
                .request(schedule(), 100, None)
                .is_err()
        );
        let shown = control(
            &mut record,
            Control::Offer { release: offer() },
            110,
            true,
            None,
        )
        .ok()
        .unwrap();
        let id = shown["window"]["id"].as_str().unwrap().to_owned();
        let claim = || Control::Claim {
            offer: pin.clone(),
            id: id.clone(),
        };
        let stale = Control::Claim {
            offer: pin.clone(),
            id: "withdrawn".into(),
        };
        assert_eq!(
            control(&mut record, stale, 121, true, None).ok().unwrap()["phase"],
            "scheduled"
        );
        assert_eq!(
            control(&mut record, claim(), 110, true, None).ok().unwrap()["phase"],
            "scheduled"
        );
        assert_eq!(
            control(&mut record, claim(), 120, false, None)
                .ok()
                .unwrap()["phase"],
            "waiting"
        );
        let got = control(&mut record, claim(), 125, true, None).ok().unwrap();
        let id = got["window"]["id"].as_str().unwrap().to_string();
        assert_eq!(
            control(&mut record, claim(), 125, true, None).ok().unwrap()["phase"],
            "installing"
        );
        assert!(
            record
                .as_mut()
                .unwrap()
                .request(Action::Cancel { id: id.clone() }, 125, None)
                .is_err()
        );
        let report = |id| Control::Report {
            offer: pin.clone(),
            id,
            passed: true,
            reason: None,
        };
        assert!(control(&mut record, report("wrong".into()), 130, true, None).is_err());
        assert!(control(&mut record, report(id), 130, true, None).is_ok());
        assert_eq!(record.unwrap().status(140, None)["current"]["sequence"], 2);
    }

    #[test]
    fn a_refused_switch_says_why_and_ends_or_holds_the_booking() {
        let pin = offer().offer;
        let mut record = None;
        let offered = Control::Offer { release: offer() };
        control(&mut record, offered, 100, true, None).ok().unwrap();
        let book = |record: &mut Option<Record>| {
            let r = record.as_mut().unwrap();
            let schedule = Action::Schedule {
                offer: pin.clone(),
                start: None,
                confirmed: true,
            };
            r.request(schedule, 100, None).ok().unwrap();
            assert_eq!(r.status(100, None)["reason"], Value::Null);
            r.plan.as_ref().unwrap().id.clone()
        };
        // As the release tool sends it.
        let report = |id: &str, reason: Value| {
            let mut body = json!({"action":"report","offer":pin,"id":id,"passed":false});
            if !reason.is_null() {
                body["reason"] = reason;
            }
            serde_json::from_value::<Control>(body).unwrap()
        };
        let why = json!({"de":"Zu wenig Platz.","en":"Not enough room."});
        let busy = json!({"de":"Es wird noch gearbeitet.","en":"Still working.","wait":true});

        // Before the claim only a whole sentence ends or holds a booking.
        let id = book(&mut record);
        for reason in [Value::Null, json!({"de":"Nur deutsch.","en":""})] {
            assert!(control(&mut record, report(&id, reason), 110, true, None).is_err());
        }
        assert!(control(&mut record, report("other", why.clone()), 110, true, None).is_err());

        // Running work: the booking stays, and the sentence outlives the window.
        let held = control(&mut record, report(&id, busy), 110, true, None)
            .ok()
            .unwrap();
        let r = record.as_mut().unwrap();
        assert_eq!(held["phase"], "waiting");
        assert!(r.plan.is_some());
        assert!(r.expire(100 + 3600));
        let shown = r.status(100 + 3600, None);
        assert_eq!(
            (&shown["phase"], &shown["reason"]["en"]),
            (&json!("missed"), &json!("Still working."))
        );

        // No room: the booking ends at once, and the same offer can be booked again.
        let id = book(&mut record);
        control(&mut record, report(&id, why.clone()), 110, true, None)
            .ok()
            .unwrap();
        let shown = record.as_ref().unwrap().status(110, None);
        assert_eq!(shown["phase"], "missed");
        assert_eq!(shown["reason"]["de"], "Zu wenig Platz.");
        assert_eq!(
            (&shown["plan"], &shown["offer"]),
            (&Value::Null, &json!(pin))
        );

        // After the claim the report always counts; a sentence that does not fit is left out.
        for (reason, kept) in [
            (why.clone(), why),
            (json!({"de":"a\nb","en":"a"}), Value::Null),
        ] {
            let id = book(&mut record);
            let claim = Control::Claim {
                offer: pin.clone(),
                id: id.clone(),
            };
            control(&mut record, claim, 110, true, None).ok().unwrap();
            control(&mut record, report(&id, reason), 120, true, None)
                .ok()
                .unwrap();
            let shown = record.as_ref().unwrap().status(120, None);
            assert_eq!(shown["phase"], "failed");
            assert_eq!(shown["reason"], kept);
            // Only the next offer books again after a failed switch.
            record.as_mut().unwrap().phase = "downloaded".into();
        }

        // Nobody said anything, but work ran until the time was over.
        let id = book(&mut record);
        let claim = Control::Claim {
            offer: pin.clone(),
            id,
        };
        let r = record.as_mut().unwrap();
        r.reason = Some(Reason::new("Von vorhin.", "Said before."));
        control(&mut record, claim, 110, false, None).ok().unwrap();
        let r = record.as_mut().unwrap();
        assert!(r.expire(100 + 3600));
        assert_eq!(r.reason, Some(Reason::busy()));
    }

    #[test]
    fn what_runs_says_what_is_installed() {
        let commit = |n: u64| n.to_string().repeat(40);
        let version = |n: u64| Version {
            revision: commit(n),
            ..offer().candidate
        };
        // Booked, installed and reported.
        let mut record = None;
        let pin = offer().offer;
        assert!(
            control(
                &mut record,
                Control::Offer { release: offer() },
                100,
                true,
                None
            )
            .is_ok()
        );
        let schedule = Action::Schedule {
            offer: pin.clone(),
            start: Some(120),
            confirmed: true,
        };
        let s = record.as_mut().unwrap();
        assert!(s.request(schedule, 100, Some(&commit(1))).is_ok());
        let id = s.plan.as_ref().unwrap().id.clone();
        let claim = Control::Claim {
            offer: pin.clone(),
            id: id.clone(),
        };
        assert!(control(&mut record, claim, 125, true, Some(&commit(1))).is_ok());
        // While the release tool switches, its order stands, whichever of the two answers.
        for n in [1, 2] {
            let s = record.as_ref().unwrap().status(126, Some(&commit(n)));
            assert_eq!(
                (&s["phase"], &s["current"]["revision"]),
                (&json!("installing"), &json!(commit(1)))
            );
            // Lumen closes only after the order is taken: that it answers says it is open again only for the new one.
            assert_eq!(s["reopened"], n == 2);
        }
        let report = Control::Report {
            offer: pin.clone(),
            id,
            passed: true,
            reason: None,
        };
        assert!(control(&mut record, report, 130, true, Some(&commit(2))).is_ok());
        let installed = record.as_ref().unwrap();
        let now = installed.status(140, Some(&commit(2)));
        assert_eq!(now["phase"], "complete");
        assert_eq!(now["current"]["revision"], commit(2));
        assert_eq!(now["previous"]["revision"], commit(1));
        // A build that does not know its commit repeats the report, as before.
        assert_eq!(installed.status(140, None), now);
        // The way back: the old one runs, the offer is used up, also long after it expired.
        for at in [150, 20_000] {
            let back = installed.status(at, Some(&commit(1)));
            assert_eq!(back["phase"], "recovered");
            assert_eq!(back["current"]["revision"], commit(1));
            for gone in ["candidate", "previous", "offer", "plan"] {
                assert_eq!(back[gone], Value::Null, "{gone}");
            }
            assert_eq!(
                (&back["busy"], &back["invalid"]),
                (&json!(false), &json!(false))
            );
        }
        // A release from elsewhere, installed by hand.
        let other = installed.status(150, Some(&commit(3)));
        assert_eq!(other["phase"], "changed");
        assert_eq!(other["current"]["revision"], commit(3));
        assert_eq!(other["current"]["version"], "333333333");
        for gone in ["candidate", "previous", "offer", "plan"] {
            assert_eq!(other[gone], Value::Null, "{gone}");
        }
        // After the way back the operator offers again, and that one can be booked.
        let mut next = offer();
        next.offer = "b".repeat(64);
        next.candidate = version(3);
        next.candidate.sequence = 3;
        assert!(
            control(
                &mut record,
                Control::Offer { release: next },
                160,
                true,
                Some(&commit(1))
            )
            .is_ok()
        );
        let shown = record.as_ref().unwrap().status(160, Some(&commit(1)));
        assert_eq!(shown["phase"], "downloaded");
        assert_eq!(shown["offer"], "b".repeat(64));
        assert_eq!(shown["current"]["revision"], commit(1));
    }

    #[test]
    fn a_record_the_running_program_outdates_blocks_nothing() {
        let commit = |n: u64| n.to_string().repeat(40);
        let later = |running: u64| {
            let mut next = offer();
            next.offer = "b".repeat(64);
            next.current.revision = commit(running);
            next.candidate.revision = commit(4);
            next.candidate.sequence = 4;
            next
        };
        let record = |phase: &str| {
            Some(Record {
                release: offer(),
                checked_at: 100,
                phase: phase.into(),
                plan: Window::new("w".into(), offer().offer, Some(5_000), 100, 9999)
                    .filter(|_| phase == "scheduled"),
                last_plan: None,
                reason: None,
            })
        };
        // A failed check stays on record; what runs is shown all the same.
        let failed = record("failed").unwrap().status(200, Some(&commit(2)));
        assert_eq!(failed["phase"], "failed");
        assert_eq!(failed["current"]["revision"], commit(2));
        assert_eq!(
            record("failed").unwrap().status(200, Some(&commit(1)))["current"]["revision"],
            commit(1)
        );
        // Installed by hand while a window was booked.
        let by_hand = record("scheduled").unwrap().status(200, Some(&commit(2)));
        assert_eq!(
            (&by_hand["phase"], &by_hand["plan"]),
            (&json!("complete"), &Value::Null)
        );
        // Neither a leftover window nor a lost report of a superseded order holds up the next offer.
        for (phase, running) in [("scheduled", 2), ("scheduled", 3), ("installing", 3)] {
            let mut r = record(phase);
            let next = Control::Offer {
                release: later(running),
            };
            assert!(
                control(&mut r, next, 200, true, Some(&commit(running))).is_ok(),
                "{phase} {running}"
            );
        }
        // A live window and a running switch still do.
        for (phase, running) in [("scheduled", 1), ("installing", 1), ("installing", 2)] {
            let mut r = record(phase);
            let next = Control::Offer {
                release: later(running),
            };
            assert!(
                control(&mut r, next, 200, true, Some(&commit(running))).is_err(),
                "{phase} {running}"
            );
        }
        // One commit on both sides (bridge services only) says nothing about a way back.
        let mut bridges = record("complete").unwrap();
        bridges.release.candidate.revision = commit(1);
        assert_eq!(bridges.status(200, Some(&commit(1)))["phase"], "complete");
    }

    #[test]
    fn saved_request_expires_without_a_second_attempt() {
        let dir = std::env::temp_dir().join(Uuid::new_v4().to_string());
        let mut release = offer();
        release.expires = jiff::Timestamp::now().as_second() + 7200;
        let id = release.offer.clone();
        assert!(
            transact(&dir, |state, now| {
                control(state, Control::Offer { release }, now, true, None)?;
                let s = state.as_mut().unwrap();
                s.request(
                    Action::Schedule {
                        offer: id.clone(),
                        start: None,
                        confirmed: true,
                    },
                    now - 3600,
                    None,
                )?;
                Ok(json!(true))
            })
            .is_ok()
        );
        let got = transact(&dir, |s, now| {
            control(
                s,
                Control::Claim {
                    offer: id,
                    id: "prior".into(),
                },
                now,
                true,
                None,
            )
        })
        .ok()
        .unwrap();
        assert_eq!(got["phase"], "missed");
        let r: Record =
            serde_json::from_slice(&fs::read(dir.join("status.json")).unwrap()).unwrap();
        assert!(r.plan.is_none() && r.last_plan.is_some());
        fs::remove_dir_all(dir).unwrap();
    }
}
