//! Test builds report a network call made while the task holds a request transaction: a server that answers nothing
//! would keep the pooled connection, and with enough such calls everybody else waits. Release builds do nothing.

#[cfg(debug_assertions)]
type Open = std::collections::HashMap<Option<tokio::task::Id>, usize>;

#[cfg(debug_assertions)]
fn open() -> std::sync::MutexGuard<'static, Open> {
    static OPEN: std::sync::LazyLock<std::sync::Mutex<Open>> =
        std::sync::LazyLock::new(Default::default);
    OPEN.lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

/// Lives as long as a request transaction does.
pub(crate) struct Held(#[cfg(debug_assertions)] Option<tokio::task::Id>);

impl Default for Held {
    fn default() -> Self {
        #[cfg(debug_assertions)]
        {
            let task = tokio::task::try_id();
            *open().entry(task).or_default() += 1;
            Held(task)
        }
        #[cfg(not(debug_assertions))]
        Held()
    }
}

#[cfg(debug_assertions)]
impl Drop for Held {
    fn drop(&mut self) {
        let mut open = open();
        if let Some(count) = open.get_mut(&self.0) {
            *count -= 1;
            if *count == 0 {
                open.remove(&self.0);
            }
        }
    }
}

/// What stays for now: a function of this program in the chain of the call, and why.
#[cfg(debug_assertions)]
const STAYS: &[(&str, &str)] = &[
    (
        "inbox_send::dispatch",
        "a sent mail cannot be recalled: the draft and its grants stay held until the server's answer is recorded",
    ),
    (
        "mail_folders::change_in",
        "at most two at a time (MAIL_CHANGES): the change keeps its authority while the server carries it out",
    ),
    (
        "inbox_oauth::finish",
        "at most two sign-ins come back at a time (RETURNS)",
    ),
    (
        "infrastructure_settings::drop_reader",
        "the entry and its key at the code runtime go together: a failed removal keeps both",
    ),
    (
        "infrastructure::remove_system",
        "the entry and its key at the code runtime go together: a failed removal keeps both",
    ),
    (
        "code_targets::change",
        "server administration only: the owner's account cannot be switched off while the target is made",
    ),
    (
        "tool_remote::require",
        "asks the program's own API, which takes a second connection of the pool; three seconds at most",
    ),
    (
        "file_write::store::put",
        "an upload keeps its storage marker locked while the store takes the bytes, so the cleaner cannot remove them",
    ),
    (
        "code_workflow::event_source",
        "a mail or appointment behind a flow is read again under the task's row locks: four at once, the next is refused after five seconds",
    ),
    (
        "calendar_read::detail_value",
        "the appointment behind a task is read under its row locks: four at once, the next is refused after five seconds",
    ),
    (
        "push_background::notify",
        "a push cannot be recalled: the recipient stays locked until the push service has answered; one at a time",
    ),
    (
        "push_background::vault",
        "as push_background::notify, for the push of a Vault request",
    ),
    // The program's own code runtime from here on, not a foreign server.
    (
        "code_runtime::forward",
        "the engine proxy walks a session while it filters what this person may read",
    ),
    (
        "code_runtime::turn_materials",
        "a run proves the sources of its turn under its own transaction",
    ),
    (
        "code_runtime::change_mode",
        "the entry stays locked so that no turn starts beside the change",
    ),
    (
        "code_runtime::execution",
        "the entry stays locked so that no turn starts beside the change",
    ),
    (
        "code_runtime::apply",
        "the entry stays locked so that no turn starts beside the change",
    ),
    (
        "code_runtime::merge_fork",
        "both entries stay locked so that no turn starts beside the change",
    ),
    (
        "code_runtime::git",
        "only starts the job: the entry stays locked so that no turn starts beside it",
    ),
    (
        "code_runtime::cancel_git",
        "asks the runtime to stop a job of this entry",
    ),
    (
        "code_preview::runtime",
        "the preview socket asks its target once",
    ),
    (
        "code_preview_results::reviewed",
        "the reviewed file is compared under the transaction that stores the result",
    ),
];

/// Stands where a call leaves this program.
pub(crate) fn network() {
    #[cfg(debug_assertions)]
    {
        if !open().contains_key(&tokio::task::try_id()) {
            return;
        }
        let trace = std::backtrace::Backtrace::force_capture().to_string();
        let mut chain: Vec<&str> = Vec::new();
        for line in trace.lines() {
            let Some((_, name)) = line.split_once(": ") else {
                continue;
            };
            let Some(name) = name.strip_prefix("lumen_backend::") else {
                continue;
            };
            let name = name.split("::{").next().unwrap_or(name);
            let name = name.split("::<").next().unwrap_or(name);
            if !name.starts_with("held::") && chain.last() != Some(&name) {
                chain.push(name);
            }
        }
        if STAYS.iter().any(|(stays, _)| chain.contains(stays)) {
            return;
        }
        eprintln!(
            "lumen-backend held: network call with an open request transaction: {}",
            chain.join(" <- ")
        );
    }
}

pub(crate) trait Watched {
    /// `network` in the chain of a request, just before it is sent.
    fn watched(self) -> Self;
}

impl Watched for reqwest::RequestBuilder {
    fn watched(self) -> Self {
        network();
        self
    }
}
