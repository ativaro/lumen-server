//! The Docker package passes this default to Compose. An explicit limit always wins.

/// `total` is the memory Docker reports, in bytes. Inside an LXC a container's /proc/meminfo shows the whole
/// host; only the Docker daemon sees the machine.
pub fn worker_memory(total: Option<u64>) -> String {
    // Half of it, rounded up to a whole GiB (the total excludes RAM reserved by the kernel and firmware),
    // and never less than the 4 GiB every installation had before.
    format!("{}g", total.unwrap_or_default().div_ceil(2 << 30).max(4))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn half_the_machine_and_never_less_than_four_gib() {
        for (gib, worker) in [(4, "4g"), (6, "4g"), (8, "4g"), (16, "8g"), (64, "32g")] {
            assert_eq!(worker_memory(Some(gib << 30)), worker, "{gib} GiB");
        }
        assert_eq!(worker_memory(Some(8_000_000_000)), "4g");
        assert_eq!(worker_memory(Some(16_000_000_000)), "8g");
        assert_eq!(worker_memory(None), "4g");
    }
}
