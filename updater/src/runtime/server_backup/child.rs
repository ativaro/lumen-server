//! A job can be cancelled at any await. Keep its processes waitable even
//! after their pipe readers are dropped. Drain them before a switch.
use super::*;
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, BufReader},
    process::Child,
};

pub(crate) struct Process<'a> {
    child: Option<Child>,
    rt: &'a Runtime,
    writer: bool,
}

pub(crate) fn launch<'a>(rt: &'a Runtime, cmd: &mut Command) -> Result<Process<'a>> {
    Ok(Process {
        child: Some(cmd.kill_on_drop(true).spawn()?),
        rt,
        writer: cmd.as_std().get_program() == "restic",
    })
}
impl std::ops::Deref for Process<'_> {
    type Target = Child;
    fn deref(&self) -> &Child {
        self.child.as_ref().unwrap()
    }
}
impl std::ops::DerefMut for Process<'_> {
    fn deref_mut(&mut self) -> &mut Child {
        self.child.as_mut().unwrap()
    }
}
impl Drop for Process<'_> {
    fn drop(&mut self) {
        if let Some(mut child) = self.child.take()
            && child.id().is_some()
        {
            // The child remains waitable here, so its PID cannot be reused before the signal.
            let graceful = self.writer
                && std::process::Command::new("kill")
                    .env_clear()
                    .env("PATH", &self.rt.programs)
                    .args(["-TERM", &child.id().unwrap().to_string()])
                    .stderr(Stdio::null())
                    .status()
                    .is_ok_and(|s| s.success());
            if !graceful {
                let _ = child.start_kill();
            }
            let mut pending = self.rt.reaping.lock().unwrap();
            pending.retain(|task| !task.is_finished());
            pending.push(tokio::spawn(async move {
                if tokio::time::timeout(Duration::from_secs(10), child.wait())
                    .await
                    .is_err()
                {
                    let _ = child.kill().await;
                }
            }));
        }
    }
}
impl Process<'_> {
    pub(super) async fn capture(mut self) -> Result<Vec<u8>> {
        const FAILED: &str = "Die Serversicherung konnte nicht abgeschlossen werden.";
        let mut data = vec![];
        let mut stdout = self.stdout.take().context(DIFFERENT)?;
        // Only a restore pipes stderr. restic fails anyway once it gave up on a file, but first
        // retries every other one for minutes: the first such line ends it.
        let stderr = self.stderr.take();
        let output = async {
            stdout.read_to_end(&mut data).await?;
            Ok::<_, anyhow::Error>(())
        };
        let given_up = async {
            if let Some(stderr) = stderr {
                let mut lines = BufReader::new(stderr).split(b'\n');
                while let Some(line) = lines.next_segment().await? {
                    let error = serde_json::from_slice::<Value>(&line)
                        .is_ok_and(|row| row["message_type"] == "error");
                    ensure!(!error, FAILED);
                }
            }
            Ok(())
        };
        tokio::try_join!(output, given_up)?;
        let status = self.wait().await?;
        ensure!(!self.writer || status.code() != Some(11), LOCKED);
        ensure!(status.success(), FAILED);
        Ok(data)
    }
}

pub(super) trait Launch {
    fn start_for<'a>(&mut self, rt: &'a Runtime) -> Result<Process<'a>>;
}
impl Launch for Command {
    fn start_for<'a>(&mut self, rt: &'a Runtime) -> Result<Process<'a>> {
        launch(rt, self)
    }
}
