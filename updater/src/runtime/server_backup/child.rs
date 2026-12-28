//! A job can be cancelled at any await. Keep its processes waitable even
//! after their pipe readers are dropped. Drain them before a switch.
use super::*;
use tokio::{io::AsyncReadExt, process::Child};

pub(crate) struct Process<'a> {
    child: Option<Child>,
    rt: &'a Runtime,
}

pub(crate) fn launch<'a>(rt: &'a Runtime, cmd: &mut Command) -> Result<Process<'a>> {
    Ok(Process {
        child: Some(cmd.kill_on_drop(true).spawn()?),
        rt,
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
            let _ = child.start_kill();
            let mut pending = self.rt.reaping.lock().unwrap();
            pending.retain(|task| !task.is_finished());
            pending.push(tokio::spawn(async move {
                let _ = child.wait().await;
            }));
        }
    }
}
impl Process<'_> {
    pub(super) async fn capture(mut self) -> Result<Vec<u8>> {
        let mut data = vec![];
        self.stdout
            .take()
            .context(DIFFERENT)?
            .read_to_end(&mut data)
            .await?;
        ensure!(
            self.wait().await?.success(),
            "Die Serversicherung konnte nicht abgeschlossen werden."
        );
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
