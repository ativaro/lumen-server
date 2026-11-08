//! Kill descendants as well as a terminated child leader.
pub(crate) struct Group(pub(crate) Option<rustix::process::Pid>);
impl Group {
    pub(crate) fn stop(&mut self) -> Result<(), rustix::io::Errno> {
        let Some(pid) = self.0.take() else {
            return Ok(());
        };
        match rustix::process::kill_process_group(pid, rustix::process::Signal::KILL) {
            Ok(()) | Err(rustix::io::Errno::SRCH) => Ok(()),
            Err(error) => Err(error),
        }
    }
}
impl Drop for Group {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}
