// The scratch image has no kill(1). Supply just "kill -TERM <pid>" using Linux's
// libc, which is linked statically by the musl builder. Never signal a group.
use std::process::ExitCode;

unsafe extern "C" {
    fn kill(pid: i32, signal: i32) -> i32;
}

fn main() -> ExitCode {
    let mut args = std::env::args().skip(1);
    let Some(pid) = args
        .next()
        .filter(|s| s == "-TERM")
        .and_then(|_| args.next()?.parse::<i32>().ok())
        .filter(|pid| *pid > 1 && args.next().is_none())
    else {
        return ExitCode::FAILURE;
    };
    // SAFETY: kill(2) takes two integers, with no pointers or memory preconditions.
    let result = unsafe { kill(pid, 15) };
    if result == 0 {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}
