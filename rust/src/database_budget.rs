//! What Lumen holds of its database at most. Were all of its connections taken, the API, the worker and the health
//! checks would be refused with everyone else, so no load may get there: every pool has a highest number, and what
//! connects outside a pool goes through a gate. `tests` sum it against the `max_connections` of the deployments.
use tokio::sync::Semaphore;

/// The API's pool.
pub(crate) const API_POOL: u32 = 24;
/// The worker's pool: these beside one for each of its runs, of which it counts at most `RUNS`.
pub(crate) const WORKER_POOL: u32 = 8;
pub(crate) const RUNS: u32 = 32;
/// The pool of a helper process (`tool_dispatch::isolated_with`) and of the worker's health check. Its work holds up to
/// three at once (measured over the helper tests); with two, publishing a file or a picture fails.
pub(crate) const HELPER_POOL: u32 = 3;
/// Helper processes at once, in the worker and beside the API alike: one for each run the worker can have, and as many
/// reads of paired devices. A long one keeps its place for minutes, so few places would shut every other device out.
pub(crate) const HELPERS: usize = RUNS as usize;
/// Storage writers at once in the API and in the worker, each on a connection of its own (`file_write::put`).
pub(crate) const WRITERS: usize = 8;

pub(crate) static HELPER_PLACES: Semaphore = Semaphore::const_new(HELPERS);
/// A helper process writes one thing at a time; the API and the worker open the further places as they connect.
pub(crate) static WRITER_PLACES: Semaphore = Semaphore::const_new(1);

#[cfg(test)]
mod tests {
    use super::*;

    /// Beside its pool: the commit hints, the push and the event listener, the step locks, the guard of a reading.
    const API_OWN: usize = 5;
    /// Beside its pools: the job listener, the clock, the step locks, the guard of a reading, the places of the mail
    /// and of the calendar sync.
    const WORKER_OWN: usize = 6;
    /// Health check, migration as the API and the worker start, backup, update probe, the operator's own look.
    const OTHERS: usize = 8;

    fn most() -> usize {
        let queues: u32 = crate::worker::queue_connections();
        let worker = (WORKER_POOL + RUNS + queues) as usize + WORKER_OWN;
        let api = API_POOL as usize + API_OWN;
        // A helper has its pool and, beside it, the guard of a reading and a writer.
        let helpers = 2 * HELPERS * (HELPER_POOL as usize + 2);
        worker + api + 2 * WRITERS + helpers + OTHERS
    }

    #[test]
    fn the_database_of_every_deployment_takes_all_lumen_can_hold() {
        for (name, text) in [
            ("compose.yaml", include_str!("../../compose.yaml")),
            (
                "deploy/container/compose.yaml",
                include_str!("../../deploy/container/compose.yaml"),
            ),
            ("compose.dev.yaml", include_str!("../../compose.dev.yaml")),
            (
                "deploy/charts/lumen-server/templates/database.yaml",
                include_str!("../../deploy/charts/lumen-server/templates/database.yaml"),
            ),
        ] {
            let taken: usize = text
                .split_once("max_connections=")
                .map_or(100, |(_, rest)| {
                    rest.chars()
                        .take_while(char::is_ascii_digit)
                        .collect::<String>()
                        .parse()
                        .unwrap()
                });
            assert!(taken >= most(), "{name}: {taken} of {} needed", most());
        }
    }
}
