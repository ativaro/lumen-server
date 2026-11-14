"""Linux engine boundary. No fallback to an unrestricted process (Landlock ABI >= 6).

UAPI: https://docs.kernel.org/userspace-api/landlock.html
Called in a fresh single-threaded child, before exec; never preexec_fn in the API.
"""

import ctypes as C
import ctypes.util
import errno
import json
import os
from pathlib import Path
import platform
import resource
import re
import socket
import sys


class Rules(C.Structure):
    _fields_ = [("fs", C.c_uint64), ("net", C.c_uint64), ("scoped", C.c_uint64)]


class PathRule(C.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [("access", C.c_uint64), ("fd", C.c_int32)]


class ArgComparison(C.Structure):
    _fields_ = [("argument", C.c_uint), ("operator", C.c_uint), ("mask", C.c_uint64), ("value", C.c_uint64)]


class PortRule(C.Structure):
    _fields_ = [("access", C.c_uint64), ("port", C.c_uint64)]


def checked_remote_ports(values, *, native):
    if not isinstance(values, (list, tuple)) or len(values) > 16 or any(type(p) is not int or not 1 <= p <= 65535 for p in values):
        raise ValueError("Invalid remote MCP ports")
    if values and not native:
        raise ValueError("Remote MCP ports require a networked native scope")
    return tuple(sorted(set(values)))


def restrict(root, binary, port, read_only=(), network=True, tool_port=None, remote_ports=(),
             *, project_paths=(), native_pipes=False):
    remote_ports = checked_remote_ports(remote_ports, native=network and tool_port is not None)
    if platform.machine() not in ("x86_64", "aarch64"):
        raise RuntimeError("Unsupported sandbox architecture")
    seccomp_library = ctypes.util.find_library('seccomp') or 'libseccomp.so.2'
    libc = C.CDLL(None, use_errno=True)

    def call(number, *args):
        result = libc.syscall(number, *args)
        if result < 0:
            raise OSError(C.get_errno(), "Engine sandbox unavailable")
        return result

    abi = call(444, 0, 0, 1)
    if abi < 6:
        raise RuntimeError("Engine requires Landlock ABI 6 or newer")
    native_ipc = network and (tool_port is not None or native_pipes)
    fs = (1 << (17 if abi >= 9 else 16)) - 1
    rules = Rules(fs, 15 if abi >= 10 else 3, 3)
    fd = call(444, C.byref(rules), C.sizeof(rules), 0)
    try:

        def allow(path, rights):
            target = Path(path)
            if not target.exists():
                return
            handle = os.open(target, os.O_PATH | os.O_CLOEXEC)
            try:
                attr = PathRule(rights, handle)
                call(445, fd, 1, C.byref(attr), 0)
            finally:
                os.close(handle)

        # Libraries and executables are read-only. Only this context is writable.
        for path in ("/usr", "/lib", "/lib64", "/bin", "/etc/ssl", "/sys/devices/system/cpu", "/proc/self"):
            allow(path, 1 | 4 | 8)
        for path in (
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
        ):
            allow(path, 4)
        for path in read_only:
            allow(path, 1 | 4 | 8 if Path(path).is_dir() else 4)
        allow(binary, 1 | 4)
        allow("/dev/null", 2 | 4)
        allow(root, fs & ~((1 << 6) | (1 << 11) | (1 << 15)))
        for path in project_paths:
            allow(path, fs & ~((1 << 6) | (1 << 11) | (1 << 15)))
        # HTTPS providers + DNS only. Other Engine/API/DB TCP ports are unreachable.
        ports = ([(1, port), (2, 443), (2, 53)] + ([(4, 0), (8, 53)] if abi >= 10 else [])) if network else []
        if network and tool_port is not None:
            ports.append((2, tool_port))
            ports.extend((2, value) for value in remote_ports)
        for rights, value in ports:
            attr = PortRule(rights, value)
            call(445, fd, 2, C.byref(attr), 0)
        if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
            raise OSError(C.get_errno(), "Cannot restrict privileges")
        call(446, fd, 0)
    finally:
        os.close(fd)
    # Landlock does not mediate file metadata mutations. Deny those globally,
    # including cross-process and SysV IPC operations unnecessary for inference.
    seccomp = C.CDLL(seccomp_library)
    seccomp.seccomp_init.argtypes = [C.c_uint32]
    seccomp.seccomp_init.restype = C.c_void_p
    seccomp.seccomp_syscall_resolve_name.argtypes = [C.c_char_p]
    seccomp.seccomp_rule_add.argtypes = [C.c_void_p, C.c_uint32, C.c_int, C.c_uint]
    seccomp.seccomp_rule_add_array.argtypes = [
        C.c_void_p,
        C.c_uint32,
        C.c_int,
        C.c_uint,
        C.POINTER(ArgComparison),
    ]
    seccomp.seccomp_load.argtypes = [C.c_void_p]
    seccomp.seccomp_release.argtypes = [C.c_void_p]
    context = seccomp.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not context:
        raise RuntimeError("Cannot create seccomp policy")
    try:
        # No inherited sockets (Popen closes descriptors). Deny AF_UNIX creation.
        # Only connected stream pairs may act as Bun pipes: unlike datagrams,
        # they cannot disconnect/reconnect to another UNIX endpoint, even on ABI6.
        # Legacy/offline execution keeps the complete socketpair ban.
        # Match the low 32 bits: the kernel truncates the domain argument to int.
        compare = ArgComparison(0, 7, 0xFFFFFFFF, 1)  # SCMP_CMP_MASKED_EQ, AF_UNIX
        number = seccomp.seccomp_syscall_resolve_name(b"socket")
        if (
            number < 0
            or seccomp.seccomp_rule_add_array(context, 0x50000 | errno.EPERM, number, 1, C.byref(compare))
            != 0
        ):
            raise RuntimeError("Cannot restrict UNIX socket creation")
        if native_ipc:
            compare = ArgComparison(0, 1, 1, 0)  # SCMP_CMP_NE: socketpair domain must be AF_UNIX.
            number = seccomp.seccomp_syscall_resolve_name(b"socketpair")
            if (
                number < 0
                or seccomp.seccomp_rule_add_array(context, 0x50000 | errno.EPERM, number, 1, C.byref(compare))
                != 0
            ):
                raise RuntimeError("Cannot restrict subprocess socket pairs")
            # Require SOCK_STREAM after removing the two supported flag bits.
            # libseccomp has masked equality, but no masked inequality.
            for bit in range(32):
                mask = 1 << bit
                if mask & (socket.SOCK_CLOEXEC | socket.SOCK_NONBLOCK):
                    continue
                compare = ArgComparison(1, 7, mask, 0 if mask == socket.SOCK_STREAM else mask)
                if seccomp.seccomp_rule_add_array(
                    context, 0x50000 | errno.EPERM, number, 1, C.byref(compare)
                ) != 0:
                    raise RuntimeError("Cannot restrict subprocess pipe type")
        denied_network = () if network else ("socket", "connect", "bind", "listen", "accept", "accept4")
        denied_pairs = () if native_ipc else ("socketpair",)
        metadata = (
                "chmod",
                "fchmod",
                "fchmodat",
                "fchmodat2",
                "chown",
                "fchown",
                "lchown",
                "fchownat",
                "setxattr",
                "lsetxattr",
                "fsetxattr",
                "removexattr",
                "lremovexattr",
                "fremovexattr",
                "utime",
                "utimes",
                "futimesat",
                "utimensat",
        )
        for name in (
            denied_network + denied_pairs + metadata + (
                "ptrace",
                "process_vm_readv",
                "process_vm_writev",
                "pidfd_getfd",
                "shmget",
                "shmat",
                "msgget",
                "semget",
                "io_uring_setup",
            )
        ):
            number = seccomp.seccomp_syscall_resolve_name(name.encode())
            if number >= 0 and seccomp.seccomp_rule_add(context, 0x50000 | errno.EPERM, number, 0) != 0:
                raise RuntimeError("Cannot add seccomp policy")
        if seccomp.seccomp_load(context) != 0:
            raise RuntimeError("Cannot enforce seccomp policy")
    finally:
        seccomp.seccomp_release(context)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 1024))


def bound_to_parent(declared, actual):
    """The engine lives only as long as the process that started it.

    A container's main process is PID 1: it is a valid parent, and its death ends the whole container.
    Any other declared parent that is no longer the actual parent has already died.
    """
    return declared.isdecimal() and int(declared) >= 1 and actual == int(declared)


if __name__ == "__main__":
    try:
        parent = os.environ.pop('LUMEN_ENGINE_PARENT_PID', None)
        if parent is not None:
            if C.CDLL(None, use_errno=True).prctl(1, 9, 0, 0, 0) != 0 or not bound_to_parent(parent, os.getppid()):
                raise RuntimeError('Engine parent unavailable')
        root, binary, port, *tool_ports = sys.argv[1:]
        if len(tool_ports) > 2 or any(not re.fullmatch(r"[1-9][0-9]{0,4}", p) or int(p) > 65535 for p in [port, *tool_ports[:1]]):
            raise ValueError("Invalid engine TCP ports")
        restrict(root, binary, int(port), tool_port=int(tool_ports[0]) if tool_ports else None,
                 remote_ports=json.loads(tool_ports[1]) if len(tool_ports) == 2 else ())
        os.execve(binary, [binary, "serve", "--hostname", "127.0.0.1", "--port", port], os.environ)
    except Exception:
        sys.exit(126)
