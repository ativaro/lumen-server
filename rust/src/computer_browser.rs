//! The browser of a hand-over (`lumen_computer_hand_over`, Zielbild 149): the headless shell of Lumen's computer,
//! which the service starts itself behind the boundary of `isolate`, without a shell of hers and `~/.profile`. The
//! service steers it over a pipe (the DevTools protocol, one JSON message before each NUL); the run gets its DevTools
//! port only once she is done (`own_computer`). She alone gives it input, and what comes back to her is a picture of
//! the page, never its content. Nothing she types is kept, logged or part of an error.
use crate::own_computer::{BROWSER, BROWSER_FLAGS, READ_ONLY, browser_seconds};
use rustix::{
    fs::{Mode, OFlags, RenameFlags, openat, renameat_with},
    io::Errno,
    process::{Pid, Signal, WaitOptions, kill_process_group, waitpgid},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    io::{BufRead, BufReader, Write},
    os::unix::process::CommandExt,
    path::{Path, PathBuf},
    process::{Child, ChildStdin, ChildStdout, Command, Stdio},
    sync::{
        Arc, Condvar, Mutex, MutexGuard, PoisonError,
        atomic::{AtomicU64, Ordering},
    },
    time::{Duration, Instant},
};

/// One thing she does, as her request says it (`do`); unknown fields are refused.
#[derive(Serialize, Deserialize)]
#[serde(tag = "do", rename_all = "lowercase", deny_unknown_fields)]
pub(crate) enum Action {
    Look {
        width: u32,
        height: u32,
        scale: u8,
    },
    // `width` and `height`: of the picture she acted on.
    Mouse {
        phase: Phase,
        x: f64,
        y: f64,
        width: u32,
        height: u32,
    },
    Wheel {
        x: f64,
        y: f64,
        dx: f64,
        dy: f64,
        width: u32,
        height: u32,
    },
    Text {
        text: String,
    },
    Key {
        key: Key,
        #[serde(default)]
        shift: bool,
    },
    // With braces: a variant without them would take unknown fields.
    Back {},
    Dialog {
        accept: bool,
        #[serde(default)]
        text: String,
    },
    Close {},
}

#[derive(Serialize, Deserialize, Clone, Copy)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Phase {
    Down,
    Move,
    Up,
}

#[derive(Serialize, Deserialize, Clone, Copy, Debug)]
pub(crate) enum Key {
    Enter,
    Tab,
    Backspace,
    Delete,
    Escape,
    ArrowUp,
    ArrowDown,
    ArrowLeft,
    ArrowRight,
    Home,
    End,
    PageUp,
    PageDown,
}

impl Key {
    /// The key code a page reads.
    fn code(self) -> u16 {
        match self {
            Key::Backspace => 8,
            Key::Tab => 9,
            Key::Enter => 13,
            Key::Escape => 27,
            Key::PageUp => 33,
            Key::PageDown => 34,
            Key::End => 35,
            Key::Home => 36,
            Key::ArrowLeft => 37,
            Key::ArrowUp => 38,
            Key::ArrowRight => 39,
            Key::ArrowDown => 40,
            Key::Delete => 46,
        }
    }
}

/// How long one command may take; a picture is asked for again the next second anyway.
const SLOW: Duration = Duration::from_secs(10);
const PICTURE: Duration = Duration::from_secs(5);
/// A fast page is in the first picture of its address; a slower one says that it is loading.
const LOAD: Duration = Duration::from_secs(3);
/// An input is mostly answered at once; a new window in front, for one, keeps the answer back.
const INPUT: Duration = Duration::from_millis(500);
/// The pop-up of a select list takes no pointer here: a tap on an entry does nothing. Drawn in the page it does.
// not in frames of another site nor in shadow roots; there the list stays the browser's, chosen by keys.
const LISTS: &str = "(()=>{const s=new CSSStyleSheet();s.replaceSync('select,::picker(select){appearance:base-select!important}');document.adoptedStyleSheets=[...document.adoptedStyleSheets,s]})()";

#[derive(Clone)]
struct Page {
    target: String,
    session: String,
    loading: bool,
    /// An open window of the page (`alert` and its like), which holds the page still.
    dialog: Option<Value>,
    size: Option<(u32, u32)>,
}

#[derive(Default)]
struct State {
    /// The pages of the browser, the newest last: that one is shown (a sign-in window).
    pages: Vec<Page>,
    /// The commands whose answer somebody waits for.
    awaited: HashMap<u64, Option<Value>>,
    /// The downloads under way: the identifier one is written under and the name the site gave it.
    downloads: HashMap<String, String>,
    gone: bool,
}

/// The browser's two ends, shared with the thread that reads it: that one must act at once on a new page, which
/// waits until it is told to run, whether she looks or the run opened it.
#[derive(Clone, Default)]
struct Pipe {
    input: Arc<Mutex<Option<ChildStdin>>>,
    state: Arc<(Mutex<State>, Condvar)>,
    serial: Arc<AtomicU64>,
    /// The folder of the conversation, below which `Downloads` lies.
    folder: PathBuf,
}

fn locked<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

impl Pipe {
    fn state(&self) -> MutexGuard<'_, State> {
        locked(&self.state.0)
    }

    /// Sends one command; with `awaited` its answer is kept for `wait`.
    fn send(&self, session: Option<&str>, method: &str, params: Value, awaited: bool) -> u64 {
        let id = self.serial.fetch_add(1, Ordering::SeqCst) + 1;
        let mut message = json!({"id":id,"method":method,"params":params});
        if let Some(session) = session {
            message["sessionId"] = json!(session);
        }
        if awaited {
            self.state().awaited.insert(id, None);
        }
        let mut raw = message.to_string().into_bytes();
        raw.push(0);
        if let Some(input) = locked(&self.input).as_mut() {
            // A browser that is gone says so on its other end.
            let _ = input.write_all(&raw);
        }
        id
    }

    /// Waits until `done` says so or `patience` is over.
    fn until(&self, patience: Duration, done: impl Fn(&State) -> bool) -> MutexGuard<'_, State> {
        let deadline = Instant::now() + patience;
        let mut state = self.state();
        while !done(&state) && !state.gone {
            let Some(left) = deadline.checked_duration_since(Instant::now()) else {
                break;
            };
            state = self
                .state
                .1
                .wait_timeout(state, left)
                .unwrap_or_else(PoisonError::into_inner)
                .0;
        }
        state
    }

    /// The result of the command `id`; none where it did not come in time or an open window of the page holds it
    /// back.
    fn wait(&self, id: u64, session: Option<&str>, patience: Duration) -> Option<Value> {
        let mut state = self.until(patience, |state| {
            state.awaited.get(&id).is_some_and(Option::is_some)
                || session.is_some_and(|session| {
                    state
                        .pages
                        .iter()
                        .any(|page| page.session == session && page.dialog.is_some())
                })
        });
        let mut answer = state.awaited.remove(&id)??;
        answer.get_mut("result").map(Value::take)
    }

    fn call(&self, session: Option<&str>, method: &str, params: Value) -> Option<Value> {
        let id = self.send(session, method, params, true);
        self.wait(id, session, SLOW)
    }

    fn page(&self, session: &str) -> Option<Page> {
        self.state()
            .pages
            .iter()
            .find(|page| page.session == session)
            .cloned()
    }

    /// What the browser says on its own, or the answer to a command.
    fn heard(&self, mut message: Value) {
        let mut attached = None;
        let mut loaded = None;
        let mut complete = None;
        {
            let mut state = self.state();
            if let Some(id) = message["id"].as_u64() {
                if let Some(answer) = state.awaited.get_mut(&id) {
                    *answer = Some(message);
                }
            } else {
                let method = message["method"].take();
                let session = message["sessionId"].as_str().unwrap_or_default().to_owned();
                let params = &message["params"];
                let text = |value: &Value| value.as_str().unwrap_or_default().to_owned();
                match method.as_str().unwrap_or_default() {
                    "Target.attachedToTarget" => {
                        let session = text(&params["sessionId"]);
                        if params["targetInfo"]["type"] == "page" {
                            state.pages.push(Page {
                                target: text(&params["targetInfo"]["targetId"]),
                                session: session.clone(),
                                loading: false,
                                dialog: None,
                                size: None,
                            });
                        }
                        attached = Some((session, params["targetInfo"]["type"] == "page"));
                    }
                    // A window the page opens never runs the script for new documents: its document gets it here.
                    "Page.domContentEventFired" => loaded = Some(session),
                    "Target.detachedFromTarget" => {
                        let gone = text(&params["sessionId"]);
                        state.pages.retain(|page| page.session != gone);
                    }
                    "Browser.downloadWillBegin" => {
                        let name = text(&params["suggestedFilename"]);
                        state.downloads.insert(text(&params["guid"]), name);
                    }
                    "Browser.downloadProgress" if params["state"] != "inProgress" => {
                        let guid = text(&params["guid"]);
                        if let Some(name) = state.downloads.remove(&guid)
                            && params["state"] == "completed"
                        {
                            complete = Some((guid, name));
                        }
                    }
                    method => {
                        if let Some(page) =
                            state.pages.iter_mut().find(|page| page.session == session)
                        {
                            let main = params["frameId"] == page.target.as_str();
                            match method {
                                "Page.javascriptDialogOpening" => {
                                    let shown: String =
                                        text(&params["message"]).chars().take(2000).collect();
                                    page.dialog = Some(json!({"kind":params["type"],"text":shown}));
                                }
                                "Page.javascriptDialogClosed" => page.dialog = None,
                                "Page.frameStartedLoading" if main => page.loading = true,
                                "Page.frameStoppedLoading" if main => page.loading = false,
                                _ => {}
                            }
                        }
                    }
                }
            }
        }
        if let Some((guid, name)) = complete {
            keep(&self.folder, &guid, &name);
        }
        if let Some(session) = loaded {
            let lists = json!({"expression":LISTS});
            self.send(Some(&session), "Runtime.evaluate", lists, false);
        }
        if let Some((session, page)) = attached {
            if page {
                self.send(Some(&session), "Page.enable", json!({}), false);
                let lists = json!({"source":LISTS});
                self.send(
                    Some(&session),
                    "Page.addScriptToEvaluateOnNewDocument",
                    lists,
                    false,
                );
            }
            self.send(
                Some(&session),
                "Runtime.runIfWaitingForDebugger",
                json!({}),
                false,
            );
        }
        self.state.1.notify_all();
    }

    fn read(&self, output: ChildStdout) {
        let mut output = BufReader::new(output);
        let mut raw = Vec::new();
        while output.read_until(0, &mut raw).is_ok_and(|read| read > 0) {
            raw.pop();
            if let Ok(message) = serde_json::from_slice(&raw) {
                self.heard(message);
            }
            raw.clear();
        }
        self.state().gone = true;
        self.state.1.notify_all();
    }
}

/// Gives a complete download the name the site gave it, beside what is there already. The browser and the run's
/// commands write these folders: both names are single ones, no link is followed and nothing is replaced. Where that
/// does not work, the file stays under its identifier.
fn keep(folder: &Path, guid: &str, name: &str) {
    let single = |name: &str| !matches!(name, "" | "." | "..") && !name.contains('/');
    if !single(guid) || !single(name) {
        return;
    }
    let flags = OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
    let downloads = rustix::fs::open(folder, flags, Mode::empty())
        .and_then(|folder| openat(&folder, "Downloads", flags, Mode::empty()));
    let Ok(downloads) = downloads else {
        return;
    };
    for number in 1.. {
        let to = numbered(name, number);
        let moved = renameat_with(&downloads, guid, &downloads, to, RenameFlags::NOREPLACE);
        if moved != Err(Errno::EXIST) {
            return;
        }
    }
}

/// The name of the `number`th file called `name`, as browsers write it (`rechnung (2).pdf`), no longer than a file
/// name may be: the stem gives way, not the ending.
fn numbered(name: &str, number: u32) -> String {
    let (stem, ending) = match name.rfind('.') {
        Some(at) if at > 0 => name.split_at(at),
        _ => (name, ""),
    };
    let count = match number {
        1 => String::new(),
        _ => format!(" ({number})"),
    };
    let room = 255_usize.saturating_sub(count.len() + ending.len());
    format!("{}{count}{ending}", &stem[..stem.floor_char_boundary(room)])
}

/// A size as the page takes it.
fn sized(width: u32, height: u32) -> (u32, u32) {
    (width.clamp(100, 4096), height.clamp(100, 4096))
}

/// The host of an address as the browser names it; an address without one (`about:blank`) as it stands.
fn host(url: &str) -> String {
    reqwest::Url::parse(url)
        .ok()
        .and_then(|url| url.host_str().map(str::to_owned))
        .unwrap_or_else(|| url.chars().take(100).collect())
}

pub(crate) struct Browser {
    child: Child,
    pipe: Pipe,
    /// Its HOME, gone with it: the profile lives in its memory alone.
    _home: tempfile::TempDir,
    size: (u32, u32),
    /// The host of the address last opened for a card: another one opens a page of its own.
    opened: Option<String>,
    /// The page brought to the front.
    front: String,
    /// The last picture with the page and the host it was taken under: shown while a window of the page keeps a new
    /// one from being taken, and never under another name.
    picture: (String, String, String),
    pressed: bool,
}

/// The headless shell behind the boundary: it writes its own HOME and the folder of the conversation (never a folder
/// below it, which a command could turn into a link), reaches HTTPS and DNS and serves DevTools on `port`.
fn command(
    folder: &Path,
    home: &str,
    port: u16,
    scale: u8,
    language: &str,
    timezone: Option<&str>,
) -> std::io::Result<Command> {
    // Debug builds only: a stand-in for tests.
    let program = cfg!(debug_assertions)
        .then(|| std::env::var_os("LUMEN_BROWSER_BIN"))
        .flatten()
        .map_or_else(|| PathBuf::from(BROWSER), PathBuf::from);
    let mut read_only: Vec<PathBuf> = READ_ONLY.iter().map(PathBuf::from).collect();
    read_only.extend(program.parent().map(Path::to_path_buf));
    let short = language.split('-').next().unwrap_or_default();
    let mut argv = vec![
        "sh".to_owned(),
        "-c".to_owned(),
        // The pipe of `--remote-debugging-pipe` is read on 3 and written on 4.
        r#"exec /usr/bin/timeout --foreground --kill-after=5 "$0" "$@" 3<&0 4>&1 1>&2"#.to_owned(),
        browser_seconds(),
        program.to_string_lossy().into_owned(),
    ];
    argv.extend(BROWSER_FLAGS.map(str::to_owned));
    argv.extend([
        // A page she signs in to is silent.
        "--mute-audio".to_owned(),
        // Never an emulated scale: a picture taken while a page changed left every later tap at half its place.
        format!("--force-device-scale-factor={}", scale.clamp(1, 2)),
        "--remote-debugging-pipe".to_owned(),
        format!("--remote-debugging-port={port}"),
        format!("--lang={language}"),
        format!("--accept-lang={language},{short}"),
        "about:blank".to_owned(),
    ]);
    // Her language has no locale in the image, and without one that is UTF-8 a download with an umlaut in its name is
    // called "download".
    let mut environment = json!({"HOME":home,"TMPDIR":home,"PATH":"/usr/bin:/bin",
        "LANG":format!("{}.UTF-8", language.replace('-', "_")),"LC_ALL":"C.UTF-8"});
    if let Some(timezone) = timezone {
        environment["TZ"] = json!(timezone);
    }
    let spec = json!({
        "root": home,
        "binary": "/bin/sh",
        "argv": argv,
        "chdir": true,
        "env": environment,
        "scope": {
            "network": true,
            "port": port,
            "project_paths": [folder],
            "native_pipes": true,
            "metadata": true,
            "packet_pairs": true,
            "read_only": read_only,
        },
    });
    let mut command = Command::new(std::env::current_exe()?);
    command
        .args(lumen_isolate::arguments(&spec))
        .env_clear()
        .process_group(0)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    Ok(command)
}

impl Browser {
    /// Starts one that serves DevTools on `port` and saves what it downloads in `Downloads` of the conversation's
    /// `folder`, also what the run's commands download over that port: each file under an identifier until it is
    /// complete (`keep`), for the browser itself would write a second file of a name over the first.
    pub(crate) fn start(
        folder: &Path,
        port: u16,
        scale: u8,
        language: &str,
        timezone: Option<&str>,
    ) -> std::io::Result<Self> {
        let home = tempfile::Builder::new()
            .prefix("lumen-browser-")
            .tempdir()?;
        let path = std::fs::canonicalize(home.path())?;
        let path = path
            .to_str()
            .ok_or_else(|| std::io::Error::other("Folder name is not text"))?;
        let mut child = command(folder, path, port, scale, language, timezone)?.spawn()?;
        let pipe = Pipe {
            input: Arc::new(Mutex::new(child.stdin.take())),
            folder: folder.to_path_buf(),
            ..Pipe::default()
        };
        let output = child.stdout.take();
        let reader = pipe.clone();
        std::thread::spawn(move || output.map(|output| reader.read(output)));
        let browser = Self {
            child,
            pipe,
            _home: home,
            size: (390, 700),
            opened: None,
            front: String::new(),
            picture: Default::default(),
            pressed: false,
        };
        // The first answer takes as long as the program needs to start.
        let id = browser.save_downloads(true);
        let ready = browser.pipe.wait(id, None, 3 * SLOW).and_then(|_| {
            let attach = json!({"autoAttach":true,"waitForDebuggerOnStart":true,"flatten":true});
            browser.pipe.call(None, "Target.setAutoAttach", attach)
        });
        if ready.is_none()
            || browser
                .pipe
                .until(SLOW, |state| !state.pages.is_empty())
                .pages
                .is_empty()
        {
            return Err(std::io::Error::other("the browser did not start"));
        }
        Ok(browser)
    }

    /// Tells the browser where downloads go. A program that takes that over through the port, as Playwright does, takes
    /// it along when it leaves: so it is told again once the commands that had the port have ended.
    pub(crate) fn save_downloads(&self, awaited: bool) -> u64 {
        let download = json!({"behavior":"allowAndName","downloadPath":self.pipe.folder.join("Downloads"),
            "eventsEnabled":true});
        self.pipe
            .send(None, "Browser.setDownloadBehavior", download, awaited)
    }

    pub(crate) fn alive(&mut self) -> bool {
        !self.pipe.state().gone && matches!(self.child.try_wait(), Ok(None))
    }

    /// The page shown, brought to the front and in her size; a new one where none is left.
    fn front(&mut self) -> Option<Page> {
        if self.pipe.state().pages.is_empty() {
            // The next look opens the address again.
            self.opened = None;
            self.new_page()?;
        }
        let page = self.pipe.state().pages.last().cloned()?;
        if self.front != page.target {
            self.pipe.call(
                None,
                "Target.activateTarget",
                json!({"targetId":page.target}),
            );
            self.front.clone_from(&page.target);
        }
        if page.size != Some(self.size) {
            let (width, height) = self.size;
            self.pipe.call(
                Some(&page.session),
                "Emulation.setDeviceMetricsOverride",
                json!({"width":width,"height":height,"deviceScaleFactor":0,"mobile":false}),
            );
            let mut state = self.pipe.state();
            if let Some(held) = state
                .pages
                .iter_mut()
                .find(|held| held.session == page.session)
            {
                held.size = Some(self.size);
            }
        }
        Some(page)
    }

    fn new_page(&self) -> Option<()> {
        let made = self
            .pipe
            .call(None, "Target.createTarget", json!({"url":"about:blank"}))?;
        let made = made["targetId"].as_str()?;
        let found = self.pipe.until(SLOW, |state| {
            state.pages.iter().any(|page| page.target == made)
        });
        found
            .pages
            .iter()
            .any(|page| page.target == made)
            .then_some(())
    }

    /// Her size, and the card's address where it is another host than the one opened last: the first in the page
    /// there is, a later one in a page of its own. False where the address did not open: the next look tries again.
    pub(crate) fn look(&mut self, width: u32, height: u32, url: &str) -> bool {
        self.size = sized(width, height);
        let host = host(url);
        if self.opened.as_ref() == Some(&host) && !self.pipe.state().pages.is_empty() {
            return true;
        }
        if self.opened.is_some() && self.new_page().is_none() {
            return true;
        }
        if let Some(page) = self.front() {
            let to = self
                .pipe
                .call(Some(&page.session), "Page.navigate", json!({"url":url}));
            // An address that answers with a download reads as aborted; one not answered yet is still loading.
            if to
                .as_ref()
                .and_then(|to| to["errorText"].as_str())
                .is_some_and(|error| error != "net::ERR_ABORTED")
            {
                self.opened = None;
                return false;
            }
            self.opened = Some(host);
            drop(self.pipe.until(LOAD, |state| {
                state
                    .pages
                    .iter()
                    .any(|held| held.session == page.session && !held.loading)
            }));
        }
        true
    }

    /// One input to the page. After one that stayed unanswered the rest is not waited for.
    fn input(&self, page: &Page, method: &str, params: Value, patient: &mut bool) {
        let id = self
            .pipe
            .send(Some(&page.session), method, params, *patient);
        if *patient && self.pipe.wait(id, Some(&page.session), INPUT).is_none() {
            *patient = false;
        }
    }

    pub(crate) fn act(&mut self, action: &Action) {
        // Another device of hers may have looked since and left its own size: a tap means the picture she saw.
        if let Action::Mouse { width, height, .. } | Action::Wheel { width, height, .. } = action {
            self.size = sized(*width, *height);
        }
        let Some(page) = self.front() else {
            return;
        };
        let patient = &mut true;
        if let Action::Dialog { accept, text } = action {
            if page.dialog.is_some() {
                let answer = json!({"accept":accept,"promptText":text});
                self.pipe
                    .call(Some(&page.session), "Page.handleJavaScriptDialog", answer);
            }
            return;
        }
        // An open window holds the page still: what came now would act on it once the window is gone.
        if page.dialog.is_some() {
            return;
        }
        match action {
            Action::Mouse { phase, x, y, .. } => {
                let (kind, button, held) = match phase {
                    Phase::Down => ("mousePressed", "left", true),
                    Phase::Up => ("mouseReleased", "left", false),
                    Phase::Move if self.pressed => ("mouseMoved", "left", true),
                    Phase::Move => ("mouseMoved", "none", false),
                };
                self.pressed = held;
                let event = json!({"type":kind,"x":x,"y":y,"button":button,"buttons":u8::from(held),"clickCount":1});
                self.input(&page, "Input.dispatchMouseEvent", event, patient);
            }
            Action::Wheel { x, y, dx, dy, .. } => {
                let event = json!({"type":"mouseWheel","x":x,"y":y,"deltaX":dx,"deltaY":dy});
                self.input(&page, "Input.dispatchMouseEvent", event, patient);
            }
            Action::Text { text } => {
                // Key by key, as typing does: a page that jumps on to its next box after a digit hears each one.
                for character in text.chars().filter(|c| !c.is_control()) {
                    let key = character.to_string();
                    let mut down = json!({"type":"keyDown","key":key,"text":key});
                    let mut up = json!({"type":"keyUp","key":key});
                    // A field that takes digits only often asks for the key code, which letters and digits have.
                    if character.is_ascii_alphanumeric() {
                        let code = u32::from(character.to_ascii_uppercase());
                        down["windowsVirtualKeyCode"] = json!(code);
                        up["windowsVirtualKeyCode"] = json!(code);
                    }
                    self.input(&page, "Input.dispatchKeyEvent", down, patient);
                    self.input(&page, "Input.dispatchKeyEvent", up, patient);
                    if self
                        .pipe
                        .page(&page.session)
                        .is_none_or(|page| page.dialog.is_some())
                    {
                        break;
                    }
                }
            }
            Action::Key { key, shift } => {
                let name = format!("{key:?}");
                let mut down = json!({"type":"rawKeyDown","key":name,"code":name,
                    "windowsVirtualKeyCode":key.code(),"modifiers":if *shift { 8 } else { 0 }});
                let mut up = down.clone();
                up["type"] = json!("keyUp");
                if matches!(key, Key::Enter) {
                    (down["type"], down["text"]) = (json!("keyDown"), json!("\r"));
                }
                self.input(&page, "Input.dispatchKeyEvent", down, patient);
                self.input(&page, "Input.dispatchKeyEvent", up, patient);
            }
            Action::Back {} => self.back(&page),
            Action::Look { .. } | Action::Dialog { .. } | Action::Close {} => {}
        }
    }

    /// The page before; a window that has none is closed, so that a sign-in window that stays can be left.
    fn back(&self, page: &Page) {
        let Some(history) =
            self.pipe
                .call(Some(&page.session), "Page.getNavigationHistory", json!({}))
        else {
            return;
        };
        let before = history["currentIndex"]
            .as_u64()
            .and_then(|at| history["entries"].get(usize::try_from(at).ok()?.checked_sub(1)?))
            .filter(|entry| entry["url"] != "about:blank");
        if let Some(entry) = before {
            let to = json!({"entryId":entry["id"]});
            self.pipe
                .call(Some(&page.session), "Page.navigateToHistoryEntry", to);
        } else if self.pipe.state().pages.len() > 1 {
            self.pipe
                .call(None, "Target.closeTarget", json!({"targetId":page.target}));
            // The picture that answers is the page below already.
            drop(self.pipe.until(INPUT, |state| {
                state.pages.iter().all(|held| held.session != page.session)
            }));
        }
    }

    /// What she sees: a picture of the page, its host as the browser names it, its title and an open window of it.
    pub(crate) fn view(&mut self, fresh: bool) -> Option<Value> {
        // What nobody waits for any more.
        self.pipe.state().awaited.clear();
        let mut found = None;
        for _ in 0..2 {
            let page = self.front()?;
            let of = json!({"targetId":page.target});
            if let Some(info) = self.pipe.call(None, "Target.getTargetInfo", of) {
                found = Some((page, info));
                break;
            }
            // A click closed the very window it was made in: the page below is next, once the browser says so.
            drop(self.pipe.until(INPUT, |state| {
                state.pages.iter().all(|held| held.session != page.session)
            }));
        }
        let (page, mut info) = found?;
        let named = |info: &Value| host(info["targetInfo"]["url"].as_str().unwrap_or_default());
        if page.dialog.is_none() {
            // The name over a picture is the one the page had before and after it was taken: one that moved on to
            // another host meanwhile is taken again.
            for _ in 0..2 {
                let before = named(&info);
                let shot = json!({"format":"jpeg","quality":70,"optimizeForSpeed":true});
                let id = self
                    .pipe
                    .send(Some(&page.session), "Page.captureScreenshot", shot, true);
                let shot = self.pipe.wait(id, Some(&page.session), PICTURE);
                let of = json!({"targetId":page.target});
                let Some(after) = self.pipe.call(None, "Target.getTargetInfo", of) else {
                    break;
                };
                info = after;
                if before == named(&info) {
                    if let Some(mut shot) = shot
                        && let Value::String(data) = shot["data"].take()
                    {
                        self.picture = (page.target.clone(), before, data);
                    }
                    break;
                }
            }
        }
        // As it is now: the picture may have waited for a window that opened meanwhile.
        let page = self.pipe.page(&page.session).unwrap_or(page);
        let (width, height) = self.size;
        let name = named(&info);
        let (of, under, data) = &self.picture;
        let image = if *of == page.target && *under == name {
            data.as_str()
        } else {
            ""
        };
        Some(json!({
            "image":image,
            "width":width,
            "height":height,
            "host":name,
            "title":info["targetInfo"]["title"],
            "loading":page.loading,
            "fresh":fresh,
            "dialog":page.dialog,
        }))
    }
}

impl Drop for Browser {
    fn drop(&mut self) {
        // With its pipe closed the browser ends itself and takes its processes with it.
        locked(&self.pipe.input).take();
        // They share a group of their own. Where the service is the first process (no init), what the browser leaves
        // behind becomes its child and is reaped here, the leader first through its handle.
        let group = Pid::from_child(&self.child);
        let kill = Instant::now() + Duration::from_secs(5);
        let mut killed = false;
        loop {
            if !matches!(self.child.try_wait(), Ok(None)) {
                match waitpgid(group, WaitOptions::NOHANG) {
                    Ok(Some(_)) => continue,
                    Ok(None) => {}
                    // None of them is left.
                    Err(_) => return,
                }
            }
            if !killed && Instant::now() >= kill {
                let _ = kill_process_group(group, Signal::KILL);
                killed = true;
            } else if Instant::now() >= kill + Duration::from_secs(2) {
                return;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_request_takes_one_action_and_no_field_it_does_not_know() {
        let read = |raw: &str| serde_json::from_str::<Action>(raw).is_ok();
        for good in [
            r#"{"do":"look","width":390,"height":700,"scale":2}"#,
            r#"{"do":"mouse","phase":"down","x":1,"y":2.5,"width":390,"height":700}"#,
            r#"{"do":"wheel","x":1,"y":2,"dx":0,"dy":100,"width":390,"height":700}"#,
            r#"{"do":"text","text":"a"}"#,
            r#"{"do":"key","key":"ArrowUp"}"#,
            r#"{"do":"key","key":"Tab","shift":true}"#,
            r#"{"do":"back"}"#,
            r#"{"do":"dialog","accept":true,"text":"x"}"#,
            r#"{"do":"close"}"#,
        ] {
            assert!(read(good), "{good}");
        }
        for bad in [
            r#"{"do":"back","x":1}"#,
            r#"{"do":"close","x":1}"#,
            r#"{"do":"text","text":"a","x":1}"#,
            r#"{"do":"key","key":"F5"}"#,
            r#"{"do":"release"}"#,
            r#"{"do":"navigate","url":"https://example.org"}"#,
            r#"{}"#,
        ] {
            assert!(!read(bad), "{bad}");
        }
    }

    #[test]
    fn a_further_file_of_a_name_is_numbered_before_its_ending() {
        for (name, number, expected) in [
            ("rechnung.pdf", 1, "rechnung.pdf"),
            ("rechnung.pdf", 2, "rechnung (2).pdf"),
            ("Rechnung 12.2026.pdf", 3, "Rechnung 12.2026 (3).pdf"),
            ("rechnung", 2, "rechnung (2)"),
            (".profile", 2, ".profile (2)"),
        ] {
            assert_eq!(numbered(name, number), expected);
        }
        // A file name holds 255 bytes; "ü" takes two.
        let long = numbered(&format!("{}.pdf", "ü".repeat(200)), 12);
        assert!(long.len() <= 255 && long.ends_with("ü (12).pdf"), "{long}");
    }

    #[test]
    fn the_host_is_the_one_the_address_really_names() {
        assert_eq!(
            host("https://user@bank.example.org:8443/a?b"),
            "bank.example.org"
        );
        assert_eq!(host("https://bänk.example/"), "xn--bnk-qla.example");
        assert_eq!(host("about:blank"), "about:blank");
    }
}
