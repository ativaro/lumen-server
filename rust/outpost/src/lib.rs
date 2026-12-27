//! A Lumen Außenposten (outpost) reaches systems in another network for the server. This library is
//! what both sides share: the hash a yes is bound to, the job the server sends and the check the
//! outpost runs before anything goes out. `lumen-backend` uses it for the same hash and job; the
//! program `lumen-outpost` (feature `program`) runs the jobs.
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

/// The hash of a text under a title, as Lumen binds an approval or a yes to content.
pub fn hash(title: &str, body: &str) -> String {
    let digest = Sha256::digest(format!("{}:{title}{body}", title.chars().count()));
    digest.iter().map(|byte| format!("{byte:02x}")).collect()
}

/// What the owner's yes is bound to: this system and exactly these lines, each with its kind, for
/// a restore point or a line of the way back that role, and the text it gets on its input, in this
/// order. A plan that differs in anything has another hash.
pub fn plan_hash(system: &Value, steps: &[Value]) -> String {
    let lines: Vec<Value> = steps
        .iter()
        // Stored, a line of the way back carries `back`; as the page lists it, the role `back`.
        .map(|step| {
            let mut line = vec![step["kind"].clone(), step["line"].clone()];
            if step["role"] == "before" {
                line.push(json!("before"));
            } else if step["back"] == true || step["role"] == "back" {
                line.push(json!("back"));
            }
            // An object, so that no text on an input can pass for a role.
            if let Some(input) = step["input"].as_str() {
                line.push(json!({ "input": input }));
            }
            Value::Array(line)
        })
        .collect();
    hash("plan", &json!([system, lines]).to_string())
}

/// One command line the server sends an outpost to run over SSH at a system of its network.
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Job {
    pub id: String,
    /// The system the line is for, as the plan names it.
    pub system: String,
    pub host: String,
    pub port: u16,
    pub user: String,
    /// The one host key the system may show (`ssh-ed25519 AAAA…`).
    pub host_key: String,
    pub line: String,
    /// `reads`: a reading line, checked by the server against an approved task or a Lesezugang.
    /// `changes`: a line of a plan someone said yes to, sent with that plan. `scan`: no line, only
    /// the host keys the system shows, when it is entered.
    pub kind: String,
    /// The plan the yes was given for: its steps and the hash of them.
    #[serde(default)]
    pub plan: Option<Plan>,
    pub seconds: u64,
    /// A changing line is never cut off for its output.
    #[serde(default)]
    pub whole: bool,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Plan {
    pub steps: Vec<Value>,
    pub hash: String,
}

impl Plan {
    /// Marks the step that goes out now, the one with this line and this text on its input: the
    /// outpost feeds the line from it. The hash does not read the mark.
    pub fn now(mut self, line: &str, input: &str) -> Plan {
        if let Some(step) = self.steps.iter_mut().find(|step| {
            step["kind"] == "changes" && step["line"] == line && step["input"] == input
        }) {
            step["now"] = json!(true);
        }
        self
    }
}

/// The step of the permitted plan a changing job runs: the one marked `now`, without a mark one
/// with this line that gets no input.
fn step(job: &Job) -> Option<&Value> {
    let steps = &job.plan.as_ref()?.steps;
    let runs = |step: &&Value| step["kind"] == "changes" && step["line"] == job.line.as_str();
    match steps.iter().find(|step| step["now"] == true) {
        Some(step) => Some(step).filter(runs),
        None => steps
            .iter()
            .find(|step| runs(step) && step["input"].is_null()),
    }
}

/// What the line of an admissible job gets on its input: the text of its step in the permitted
/// plan, and nothing for a reading line.
pub fn input(job: &Job) -> &str {
    step(job)
        .filter(|_| job.kind == "changes")
        .and_then(|step| step["input"].as_str())
        .unwrap_or_default()
}

/// What an outpost answers for a job: how the line ended, or why it was not sent.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Answer {
    pub id: String,
    /// Whether the line went out at all.
    pub sent: bool,
    #[serde(default)]
    pub exit_code: Option<i64>,
    #[serde(default)]
    pub output: String,
    #[serde(default)]
    pub truncated: bool,
    /// `refused` (the check below), `host_key`, `denied`, `slow`, `unreachable`.
    #[serde(default)]
    pub failure: Option<String>,
    #[serde(default)]
    pub detail: String,
}

/// The longest a line may run, as at the server.
pub const SECONDS: u64 = 900;

/// The outpost's own check before anything goes out: a well-formed line to a well-formed target; a
/// changing line only as a step of the plan sent with it, whose hash is the hash of exactly these
/// steps for exactly this system. `Err` names why nothing is sent.
pub fn admissible(job: &Job) -> Result<(), &'static str> {
    let plain = |text: &str, most: usize| {
        !text.is_empty() && text.len() <= most && !text.chars().any(char::is_control)
    };
    if job.id.len() != 36
        || !job.id.chars().all(|c| c.is_ascii_hexdigit() || c == '-')
        || !plain(&job.system, 64)
        || !plain(&job.host, 253)
        || job.host.starts_with('-')
        || !job
            .host
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | ':' | '-'))
        || job.port == 0
        || !plain(&job.user, 64)
        || job.user.starts_with('-')
        || !job
            .user
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-'))
        || !(1..=SECONDS).contains(&job.seconds)
    {
        return Err("Der Auftrag ist ungültig.");
    }
    if job.kind == "scan" {
        return if job.line.is_empty() && job.host_key.is_empty() && job.plan.is_none() {
            Ok(())
        } else {
            Err("Der Auftrag ist ungültig.")
        };
    }
    if !job.host_key.starts_with("ssh-") && !job.host_key.starts_with("ecdsa-")
        || !plain(&job.host_key, 2000)
        || !plain(&job.line, 8000)
        || job.line.starts_with('-')
    {
        return Err("Der Auftrag ist ungültig.");
    }
    match job.kind.as_str() {
        "reads" => Ok(()),
        "changes" => {
            let plan = job
                .plan
                .as_ref()
                .ok_or("Eine ändernde Zeile kommt nur mit dem Plan, den jemand erlaubt hat.")?;
            if plan.steps.is_empty() || plan_hash(&json!(job.system), &plan.steps) != plan.hash {
                return Err("Der Plan passt nicht zu seinem Hash. Nichts wird ausgeführt.");
            }
            if step(job).is_none() {
                return Err("Diese Zeile steht in dem Plan nicht als ändernde Zeile.");
            }
            Ok(())
        }
        _ => Err("Der Auftrag ist ungültig."),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn job(kind: &str, line: &str, plan: Option<Plan>) -> Job {
        Job {
            id: "33333333-3333-4333-8333-333333333333".into(),
            system: "11111111-1111-4111-8111-111111111111".into(),
            host: "10.0.0.5".into(),
            port: 22,
            user: "lumen".into(),
            host_key: "ssh-ed25519 AAAAC3Synthetic".into(),
            line: line.into(),
            kind: kind.into(),
            plan,
            seconds: 60,
            whole: kind == "changes",
        }
    }

    #[test]
    fn a_changing_line_goes_out_only_with_the_plan_its_hash_names() {
        let steps = vec![
            json!({"kind":"reads","line":"cat /srv/stand"}),
            json!({"kind":"changes","line":"wartung einspielen"}),
        ];
        let system = json!("11111111-1111-4111-8111-111111111111");
        let plan = Plan {
            hash: plan_hash(&system, &steps),
            steps: steps.clone(),
        };
        assert_eq!(admissible(&job("reads", "cat /srv/stand", None)), Ok(()));
        assert_eq!(
            admissible(&job("changes", "wartung einspielen", Some(plan.clone()))),
            Ok(())
        );
        // Without the plan, with another hash, with a line the plan does not hold, or with a reading
        // line of the plan sent as changing: nothing goes out.
        assert!(admissible(&job("changes", "wartung einspielen", None)).is_err());
        let mut forged = plan.clone();
        forged.hash = "0".repeat(64);
        assert!(admissible(&job("changes", "wartung einspielen", Some(forged))).is_err());
        assert!(admissible(&job("changes", "rm -rf /srv", Some(plan.clone()))).is_err());
        assert!(admissible(&job("changes", "cat /srv/stand", Some(plan.clone()))).is_err());
        let mut other = job("changes", "wartung einspielen", Some(plan));
        other.system = "22222222-2222-4222-8222-222222222222".into();
        assert!(admissible(&other).is_err());
        // A scan has no line and no key; a line without the host key never goes out.
        let mut scan = job("scan", "", None);
        scan.host_key.clear();
        assert_eq!(admissible(&scan), Ok(()));
        scan.line = "uptime".into();
        assert!(admissible(&scan).is_err());
        let mut unpinned = job("reads", "uptime", None);
        unpinned.host_key.clear();
        assert!(admissible(&unpinned).is_err());
        // The job's id names a file for one connection: a UUID and nothing else.
        let mut named = job("reads", "uptime", None);
        named.id = "../x y%".into();
        assert!(admissible(&named).is_err());
        // Nothing that SSH reads as its own option.
        assert!(admissible(&job("reads", "-oProxyCommand=x", None)).is_err());
        let mut odd = job("reads", "uptime", None);
        odd.host = "-oProxyCommand=x".into();
        assert!(admissible(&odd).is_err());
    }

    #[test]
    fn a_line_gets_exactly_the_text_its_permitted_step_names() {
        let line = "tee /etc/app.conf";
        let steps = vec![
            json!({"kind":"changes","line":line,"input":"port = 1\n"}),
            json!({"kind":"changes","line":line,"back":true,"input":"port = 0\n"}),
        ];
        let system = json!("11111111-1111-4111-8111-111111111111");
        let plan = Plan {
            hash: plan_hash(&system, &steps),
            steps: steps.clone(),
        };
        // The same line twice: the mark says which step, the hash does not read it.
        for text in ["port = 1\n", "port = 0\n"] {
            let sent = job("changes", line, Some(plan.clone().now(line, text)));
            assert_eq!((admissible(&sent), input(&sent)), (Ok(()), text));
        }
        // Without a mark, a step that gets no input: here there is none.
        assert!(admissible(&job("changes", line, Some(plan.clone()))).is_err());
        // Another text than the permitted one has another hash; a mark at another line names nothing.
        let mut forged = plan.clone().now(line, "port = 1\n");
        forged.steps[0]["input"] = json!("port = 2\n");
        assert!(admissible(&job("changes", line, Some(forged))).is_err());
        assert!(
            admissible(&job(
                "changes",
                "uptime",
                Some(plan.clone().now(line, "port = 1\n"))
            ))
            .is_err()
        );
        // A reading job never gets the text of a plan.
        assert_eq!(
            input(&job("reads", line, Some(plan.now(line, "port = 1\n")))),
            ""
        );
        // A text on the input is part of the hash, and none of it can pass for a role.
        let hashed = |step: Value| plan_hash(&system, &[step]);
        let plain = hashed(json!({"kind":"changes","line":line}));
        let fed = hashed(json!({"kind":"changes","line":line,"input":"back"}));
        let back = hashed(json!({"kind":"changes","line":line,"back":true}));
        assert!(plain != fed && fed != back);
    }

    #[test]
    fn the_plan_hash_is_the_one_the_server_has_always_given() {
        // The same text the server hashed before this library existed (`4:plan` + JSON).
        let steps = vec![json!({"kind":"changes","line":"touch /tmp/x"})];
        let system = json!("s");
        let text = format!("4:plan{}", json!([system, [["changes", "touch /tmp/x"]]]));
        let expected: String = Sha256::digest(text)
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        assert_eq!(plan_hash(&system, &steps), expected);
    }
}
