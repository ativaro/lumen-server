//! isolate: the kernel boundary for a helper program, applied in this fresh single-threaded process
//! right before it becomes that program. No fallback to an unrestricted process (Landlock ABI >= 6).
//!
//! `lumen-backend isolate <spec JSON>` — the caller describes the scope; this program never widens it.
//! Same rules as `server/sandbox.py`, which no longer ships and remains as the tests' comparison.
//! UAPI: https://docs.kernel.org/userspace-api/landlock.html
use rustix::process::Resource;
use serde::Deserialize;
use std::{
    collections::BTreeMap,
    io::{Error, ErrorKind, Result},
    os::{
        fd::{AsRawFd, FromRawFd, OwnedFd},
        unix::{fs::OpenOptionsExt, process::CommandExt},
    },
    path::{Path, PathBuf},
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Spec {
    /// The only writable folder.
    root: PathBuf,
    binary: PathBuf,
    /// Complete argument vector, including `argv[0]`.
    argv: Vec<String>,
    /// The helper's whole environment; without it the caller's environment passes on.
    env: Option<BTreeMap<String, String>>,
    /// The starter must still be this process's parent, and its death ends the helper.
    parent: Option<u32>,
    #[serde(default)]
    chdir: bool,
    #[serde(default)]
    limits: Limits,
    #[serde(default)]
    scope: Scope,
}

#[derive(Deserialize, Default)]
#[serde(deny_unknown_fields)]
struct Limits {
    memory: Option<u64>,
    file: Option<u64>,
    cpu: Option<u64>,
}

#[derive(Deserialize, Default)]
#[serde(deny_unknown_fields)]
pub struct Scope {
    /// TCP port the helper may listen on.
    #[serde(default)]
    port: u16,
    #[serde(default)]
    read_only: Vec<PathBuf>,
    /// HTTPS and DNS only; without it no socket at all.
    #[serde(default)]
    network: bool,
    tool_port: Option<u16>,
    /// The port of the model provider the helper reaches itself, when it is not 443: the administration approved
    /// an address of the person's own, such as `http://10.0.0.5:11434`.
    provider_port: Option<u16>,
    #[serde(default)]
    remote_ports: Vec<u16>,
    /// Further TCP ports the helper may listen on and connect to: the other ports of its project.
    #[serde(default)]
    own_ports: Vec<u16>,
    #[serde(default)]
    project_paths: Vec<PathBuf>,
    #[serde(default)]
    native_pipes: bool,
    /// Let the helper change file modes, owners, times and extended attributes (git, pip, tar and
    /// compilers need it): the person's computer on the Server. Landlock does not mediate these calls,
    /// so the path alone decides which file they reach.
    #[serde(default)]
    metadata: bool,
    /// Also allow connected SEQPACKET pairs (a browser's own processes need them): like stream pairs
    /// they cannot be pointed at another endpoint.
    #[serde(default)]
    packet_pairs: bool,
}

fn failed(text: &'static str) -> Error {
    Error::new(ErrorKind::PermissionDenied, text)
}

fn call(result: libc::c_long) -> Result<libc::c_long> {
    if result < 0 {
        Err(Error::last_os_error())
    } else {
        Ok(result)
    }
}

/// The kernel's Landlock version, or a new ruleset for `rules`.
fn ruleset(rules: Option<&Ruleset>) -> Result<libc::c_long> {
    let (pointer, size, flags) = match rules {
        Some(rules) => (std::ptr::from_ref(rules), size_of::<Ruleset>(), 0u32),
        None => (std::ptr::null(), 0, 1),
    };
    // SAFETY: the pointer is null with size 0, or a live `Ruleset` of exactly that size.
    call(unsafe { libc::syscall(libc::SYS_landlock_create_ruleset, pointer, size, flags) })
}

fn add_rule<T>(ruleset: &OwnedFd, kind: u32, rule: &T) -> Result<()> {
    // SAFETY: `rule` is the live attribute structure the kernel reads for this rule kind.
    call(unsafe {
        libc::syscall(
            libc::SYS_landlock_add_rule,
            ruleset.as_raw_fd(),
            kind,
            std::ptr::from_ref(rule),
            0u32,
        )
    })
    .map(drop)
}

/// From here on this thread can only lose rights.
fn enforce(ruleset: &OwnedFd, filter: &[libc::sock_filter]) -> Result<()> {
    rustix::thread::set_no_new_privs(true)?;
    // SAFETY: a system call on a file descriptor, without pointers.
    call(unsafe { libc::syscall(libc::SYS_landlock_restrict_self, ruleset.as_raw_fd(), 0u32) })?;
    let program = libc::sock_fprog {
        len: filter.len() as u16,
        filter: filter.as_ptr().cast_mut(),
    };
    // SAFETY: `program` points at `filter`, which the kernel copies during the call.
    call(unsafe {
        libc::syscall(
            libc::SYS_seccomp,
            libc::SECCOMP_SET_MODE_FILTER,
            0u32,
            std::ptr::from_ref(&program),
        )
    })
    .map(drop)
}

// Landlock access bits (linux/landlock.h).
const EXECUTE: u64 = 1;
const WRITE_FILE: u64 = 2;
const READ_FILE: u64 = 4;
const READ_DIR: u64 = 8;
const MAKE_CHAR: u64 = 1 << 6;
const MAKE_BLOCK: u64 = 1 << 11;
const IOCTL_DEV: u64 = 1 << 15;
const BIND_TCP: u64 = 1;
const CONNECT_TCP: u64 = 2;

#[repr(C)]
struct Ruleset {
    fs: u64,
    net: u64,
    scoped: u64,
}
#[repr(C, packed)]
struct PathRule {
    access: u64,
    fd: i32,
}
#[repr(C)]
struct PortRule {
    access: u64,
    port: u64,
}

fn remote_ports(scope: &Scope) -> Result<Vec<u16>> {
    if scope.remote_ports.len() > 16 || scope.remote_ports.contains(&0) {
        return Err(failed("Invalid remote MCP ports"));
    }
    if !scope.remote_ports.is_empty() && !(scope.network && scope.tool_port.is_some()) {
        return Err(failed("Remote MCP ports require a networked native scope"));
    }
    let mut ports = scope.remote_ports.clone();
    ports.sort_unstable();
    ports.dedup();
    Ok(ports)
}

/// Restricts this thread for good: files, TCP ports, IPC and (unless the scope allows them) metadata changes.
pub fn restrict(root: &Path, binary: &Path, scope: &Scope) -> Result<()> {
    let remote = remote_ports(scope)?;
    let native_ipc = scope.network && (scope.tool_port.is_some() || scope.native_pipes);
    let abi = ruleset(None)?;
    if abi < 6 {
        return Err(failed("Engine requires Landlock ABI 6 or newer"));
    }
    let fs = (1u64 << if abi >= 9 { 17 } else { 16 }) - 1;
    let created = ruleset(Some(&Ruleset {
        fs,
        net: if abi >= 10 { 15 } else { 3 },
        scoped: 3,
    }))?;
    // SAFETY: the kernel just returned this descriptor to this process alone.
    let rules = unsafe { OwnedFd::from_raw_fd(created as i32) };
    let allow = |path: &Path, access: u64| -> Result<()> {
        if !path.exists() {
            return Ok(());
        }
        let handle = std::fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_PATH)
            .open(path)?;
        add_rule(
            &rules,
            1,
            &PathRule {
                access,
                fd: handle.as_raw_fd(),
            },
        )
    };
    // Libraries and executables are read-only. Only this context is writable.
    for path in [
        "/usr",
        "/lib",
        "/lib64",
        "/bin",
        "/etc/ssl",
        "/sys/devices/system/cpu",
        "/proc/self",
    ] {
        allow(Path::new(path), EXECUTE | READ_FILE | READ_DIR)?;
    }
    for path in [
        "/etc/resolv.conf",
        "/etc/hosts",
        "/etc/nsswitch.conf",
        "/etc/ld.so.cache",
        "/dev/urandom",
        "/dev/random",
        "/proc/cpuinfo",
        "/proc/meminfo",
        "/proc/sys/vm/overcommit_memory",
        "/proc/sys/vm/mmap_min_addr",
        "/sys/kernel/mm/transparent_hugepage/enabled",
    ] {
        allow(Path::new(path), READ_FILE)?;
    }
    for path in &scope.read_only {
        let access = if path.is_dir() {
            EXECUTE | READ_FILE | READ_DIR
        } else {
            READ_FILE
        };
        allow(path, access)?;
    }
    allow(binary, EXECUTE | READ_FILE)?;
    allow(Path::new("/dev/null"), WRITE_FILE | READ_FILE)?;
    let writable = fs & !(MAKE_CHAR | MAKE_BLOCK | IOCTL_DEV);
    allow(root, writable)?;
    for path in &scope.project_paths {
        allow(path, writable)?;
    }
    // HTTPS providers, the one port of an approved own provider address, and DNS only. Other Engine/API/DB TCP ports
    // are unreachable.
    let mut ports = Vec::new();
    if scope.network {
        ports.extend([
            (BIND_TCP, scope.port),
            (CONNECT_TCP, 443),
            (CONNECT_TCP, 53),
        ]);
        if abi >= 10 {
            ports.extend([(4, 0), (8, 53)]);
        }
        if let Some(provider) = scope.provider_port.filter(|port| *port > 0) {
            ports.push((CONNECT_TCP, provider));
        }
        if let Some(tool) = scope.tool_port {
            ports.push((CONNECT_TCP, tool));
            ports.extend(remote.iter().map(|port| (CONNECT_TCP, *port)));
        }
        for port in &scope.own_ports {
            ports.extend([(BIND_TCP, *port), (CONNECT_TCP, *port)]);
        }
    }
    for (access, port) in ports {
        add_rule(
            &rules,
            2,
            &PortRule {
                access,
                port: port.into(),
            },
        )?;
    }
    enforce(
        &rules,
        &filter(
            scope.network,
            native_ipc,
            scope.metadata,
            scope.packet_pairs,
        ),
    )?;
    limit(Resource::Core, 0, false)?;
    limit(Resource::Nofile, 1024, false)
}

// By path, of Linux 6.13 and 6.17, which Landlock does not see. `libc` does not name them yet.
const SETXATTRAT: libc::c_long = 463;
const REMOVEXATTRAT: libc::c_long = 466;
/// Inode flags, which no helper sets.
const FILE_SETATTR: libc::c_long = 469;

/// The calls that change a file's mode, owner, times or extended attributes.
const METADATA: &[libc::c_long] = &[
    libc::SYS_fchmod,
    libc::SYS_fchmodat,
    libc::SYS_fchmodat2,
    libc::SYS_fchown,
    libc::SYS_fchownat,
    libc::SYS_setxattr,
    libc::SYS_lsetxattr,
    libc::SYS_fsetxattr,
    libc::SYS_removexattr,
    libc::SYS_lremovexattr,
    libc::SYS_fremovexattr,
    libc::SYS_utimensat,
    SETXATTRAT,
    REMOVEXATTRAT,
    #[cfg(target_arch = "x86_64")]
    libc::SYS_chmod,
    #[cfg(target_arch = "x86_64")]
    libc::SYS_chown,
    #[cfg(target_arch = "x86_64")]
    libc::SYS_lchown,
    #[cfg(target_arch = "x86_64")]
    libc::SYS_utime,
    #[cfg(target_arch = "x86_64")]
    libc::SYS_utimes,
    #[cfg(target_arch = "x86_64")]
    libc::SYS_futimesat,
];

/// Landlock does not mediate file metadata mutations. They are denied here for every path unless the
/// scope allows them; the cross-process and SysV IPC calls no helper needs are denied always, and a resource limit
/// may be read or set only as the caller's own (pid 0): `kill` is closed to others, a limit of nought is not.
/// Everything else stays allowed.
fn filter(
    network: bool,
    native_ipc: bool,
    metadata: bool,
    packet_pairs: bool,
) -> Vec<libc::sock_filter> {
    const DENY: u32 = libc::SECCOMP_RET_ERRNO | libc::EPERM as u32;
    const LOAD: u16 = (libc::BPF_LD | libc::BPF_W | libc::BPF_ABS) as u16;
    const EQUAL: u16 = (libc::BPF_JMP | libc::BPF_JEQ | libc::BPF_K) as u16;
    const RETURN: u16 = (libc::BPF_RET | libc::BPF_K) as u16;
    const NUMBER: u32 = 0;
    const ARGUMENT: u32 = 16; // seccomp_data.args; each is 8 bytes, low word first
    let stmt = |code, k| libc::sock_filter {
        code,
        jt: 0,
        jf: 0,
        k,
    };
    let jump = |code, k, jt, jf| libc::sock_filter { code, jt, jf, k };
    #[cfg(target_arch = "x86_64")]
    const ARCH: u32 = 0xC000_003E;
    #[cfg(target_arch = "aarch64")]
    const ARCH: u32 = 0xC000_00B7;
    let mut program = vec![
        stmt(LOAD, 4),
        jump(EQUAL, ARCH, 1, 0),
        stmt(RETURN, libc::SECCOMP_RET_KILL_PROCESS),
        stmt(LOAD, NUMBER),
    ];
    // The x32 numbers name the same calls a second time; no helper uses that ABI.
    #[cfg(target_arch = "x86_64")]
    program.extend([
        jump(
            (libc::BPF_JMP | libc::BPF_JGE | libc::BPF_K) as u16,
            0x4000_0000,
            0,
            1,
        ),
        stmt(RETURN, libc::SECCOMP_RET_KILL_PROCESS),
    ]);
    let mut denied = vec![
        libc::SYS_ptrace,
        libc::SYS_process_vm_readv,
        libc::SYS_process_vm_writev,
        libc::SYS_pidfd_getfd,
        libc::SYS_shmget,
        libc::SYS_shmat,
        libc::SYS_msgget,
        libc::SYS_semget,
        libc::SYS_io_uring_setup,
        FILE_SETATTR,
    ];
    if !metadata {
        denied.extend(METADATA);
    }
    if !network {
        denied.extend([
            libc::SYS_socket,
            libc::SYS_connect,
            libc::SYS_bind,
            libc::SYS_listen,
            libc::SYS_accept,
            libc::SYS_accept4,
        ]);
    }
    if !native_ipc {
        denied.push(libc::SYS_socketpair);
    }
    for number in denied {
        program.extend([jump(EQUAL, number as u32, 0, 1), stmt(RETURN, DENY)]);
    }
    program.extend([
        jump(EQUAL, libc::SYS_prlimit64 as u32, 0, 4),
        stmt(LOAD, ARGUMENT),
        jump(EQUAL, 0, 1, 0),
        stmt(RETURN, DENY),
        stmt(LOAD, NUMBER),
    ]);
    if network {
        // No inherited sockets. Deny AF_UNIX creation; the kernel reads the domain as an int.
        program.extend([
            jump(EQUAL, libc::SYS_socket as u32, 0, 4),
            stmt(LOAD, ARGUMENT),
            jump(EQUAL, libc::AF_UNIX as u32, 0, 1),
            stmt(RETURN, DENY),
            stmt(LOAD, NUMBER),
        ]);
    }
    if native_ipc {
        // Only connected stream pairs may act as the engine's pipes (a scope with `packet_pairs` also
        // gets SEQPACKET pairs): unlike datagrams they cannot disconnect and reconnect to another UNIX
        // endpoint.
        let flags = (libc::SOCK_CLOEXEC | libc::SOCK_NONBLOCK) as u32;
        let second = if packet_pairs {
            libc::SOCK_SEQPACKET
        } else {
            libc::SOCK_STREAM
        } as u32;
        program.extend([
            jump(EQUAL, libc::SYS_socketpair as u32, 0, 12),
            stmt(LOAD, ARGUMENT),
            jump(EQUAL, libc::AF_UNIX as u32, 1, 0),
            stmt(RETURN, DENY),
            stmt(LOAD, ARGUMENT + 4),
            jump(EQUAL, 0, 1, 0),
            stmt(RETURN, DENY),
            stmt(LOAD, ARGUMENT + 8),
            stmt((libc::BPF_ALU | libc::BPF_AND | libc::BPF_K) as u16, !flags),
            jump(EQUAL, libc::SOCK_STREAM as u32, 2, 0),
            jump(EQUAL, second, 1, 0),
            stmt(RETURN, DENY),
            stmt(LOAD, NUMBER),
        ]);
    }
    program.push(stmt(RETURN, libc::SECCOMP_RET_ALLOW));
    program
}

/// Sets both limits; `within` keeps a lower limit the starter already imposed.
fn limit(resource: Resource, value: u64, within: bool) -> Result<()> {
    let value = match rustix::process::getrlimit(resource).maximum {
        Some(maximum) if within => value.min(maximum),
        _ => value,
    };
    let both = rustix::process::Rlimit {
        current: Some(value),
        maximum: Some(value),
    };
    Ok(rustix::process::setrlimit(resource, both)?)
}

fn become_helper(spec: &str) -> Result<()> {
    let spec: Spec = serde_json::from_str(spec).map_err(|_| failed("Invalid isolation request"))?;
    if !cfg!(any(target_arch = "x86_64", target_arch = "aarch64")) {
        return Err(failed("Unsupported sandbox architecture"));
    }
    if let Some(parent) = spec.parent {
        rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
        let actual = rustix::process::getppid().map(|pid| pid.as_raw_nonzero().get() as u32);
        if actual != Some(parent) {
            return Err(failed("Parent disappeared"));
        }
    }
    let (first, rest) = spec.argv.split_first().ok_or(failed("Missing program"))?;
    restrict(&spec.root, &spec.binary, &spec.scope)?;
    for (resource, value) in [
        (Resource::As, spec.limits.memory),
        (Resource::Fsize, spec.limits.file),
        (Resource::Cpu, spec.limits.cpu),
    ] {
        if let Some(value) = value {
            limit(resource, value, true)?;
        }
    }
    if spec.chdir {
        std::env::set_current_dir(&spec.root)?;
    }
    let mut command = std::process::Command::new(&spec.binary);
    command.arg0(first).args(rest);
    if let Some(env) = &spec.env {
        command.env_clear().envs(env);
    }
    Err(command.exec())
}

/// Never returns on success; 126 says the boundary or the program could not be set up.
pub fn main(arguments: &[String]) -> i32 {
    match arguments {
        [spec] => {
            let _ = become_helper(spec);
            126
        }
        _ => 126,
    }
}

/// The starter's side: the arguments that make this program the helper's launcher.
pub fn arguments(spec: &serde_json::Value) -> [String; 2] {
    ["isolate".into(), spec.to_string()]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_filter_fits_its_short_jumps_and_ends_allowing() {
        for (network, native, metadata) in [
            (false, false, false),
            (true, false, false),
            (true, true, false),
            (true, true, true),
        ] {
            let program = filter(network, native, metadata, network);
            assert!(program.len() < 255);
            let last = program.last().unwrap();
            assert_eq!(last.k, libc::SECCOMP_RET_ALLOW);
            // Every jump lands inside the program.
            for (index, step) in program.iter().enumerate() {
                if u32::from(step.code) & 0x07 == libc::BPF_JMP {
                    assert!(index + 1 + usize::from(step.jt.max(step.jf)) < program.len());
                }
            }
        }
    }

    #[test]
    fn only_a_scope_that_says_so_may_change_modes_owners_times_and_attributes() {
        let denied = |program: Vec<libc::sock_filter>| {
            program
                .windows(2)
                .filter(|pair| {
                    u32::from(pair[0].code) == libc::BPF_JMP | libc::BPF_JEQ | libc::BPF_K
                        && pair[1].k == libc::SECCOMP_RET_ERRNO | libc::EPERM as u32
                })
                .map(|pair| libc::c_long::from(pair[0].k))
                .collect::<std::collections::BTreeSet<_>>()
        };
        let scope: Scope = serde_json::from_str(r#"{"network":true}"#).unwrap();
        assert!(
            !scope.metadata,
            "every earlier request keeps the full filter"
        );
        for (network, native) in [(false, false), (true, true)] {
            let usual = denied(filter(network, native, false, false));
            let computer = denied(filter(network, native, true, false));
            assert!(METADATA.iter().all(|call| usual.contains(call)));
            let freed = usual
                .difference(&computer)
                .copied()
                .collect::<std::collections::BTreeSet<_>>();
            assert_eq!(freed, METADATA.iter().copied().collect());
            assert!(computer.is_subset(&usual) && computer.contains(&libc::SYS_ptrace));
            assert!(computer.contains(&FILE_SETATTR));
        }
    }

    #[test]
    fn a_scope_names_the_one_port_of_an_approved_own_provider() {
        let scope: Scope =
            serde_json::from_str(r#"{"network":true,"port":4000,"provider_port":11434}"#).unwrap();
        assert_eq!(scope.provider_port, Some(11434));
        assert_eq!(Scope::default().provider_port, None);
    }

    #[test]
    fn remote_ports_need_a_networked_native_scope() {
        let mut scope = Scope {
            remote_ports: vec![8443, 443, 8443],
            ..Scope::default()
        };
        assert!(remote_ports(&scope).is_err());
        scope.network = true;
        scope.tool_port = Some(4000);
        assert_eq!(remote_ports(&scope).unwrap(), [443, 8443]);
        scope.remote_ports = vec![0];
        assert!(remote_ports(&scope).is_err());
    }
}
