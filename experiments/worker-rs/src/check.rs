//! Decision engine for a single already-authorized CI check. No launcher,
//! socket, credentials, command arguments, output logs or storage live here.
use crate::{Outcome, Reservation, ReserveError, RunId, Supervisor};
use std::{num::NonZeroI32, sync::Arc};

pub type AttemptId = u128; // verification evidence, NOT the owner's bearer token
pub type WorkerId = u128;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Operation {
    Start,
    Status,
    Cancel,
    Result,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub enum Target {
    Key(String),
    Worker(WorkerId),
}

/// One transport round trip. Old or foreign tickets cannot discharge a check.
#[must_use]
#[derive(Debug)]
pub struct Ticket {
    identity: Arc<()>,
    sequence: u64,
    operation: Operation,
    target: Target,
}

impl Ticket {
    pub fn operation(&self) -> Operation {
        self.operation
    }

    pub fn target(&self) -> &Target {
        &self.target
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum WorkerState {
    Running,
    Done, // validated zero exit
    Failed(Option<NonZeroI32>),
    Cancelled(Option<i32>),
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Refusal {
    Admission,
    Impossible,
    Launch,
    Denied,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Reply {
    Report(WorkerId, WorkerState),
    CancelAck(WorkerId, bool),
    StartRefused(Refusal),
    /// Unknown status is not a definitive refusal. Never retry a launch on it.
    Uncertain,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Disposition {
    Passed,
    Failed(Option<NonZeroI32>),
    Cancelled,
    Deferred,
    Refused(Refusal),
}

/// Process evidence only. A successful check alone must not approve a tree.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Completion {
    pub run_id: RunId,
    pub attempt_id: AttemptId,
    pub worker_id: Option<WorkerId>,
    pub disposition: Disposition,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Error {
    Stale,
    WrongReply,
    WrongWorker,
    NotFinished,
    NotCommitted,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Step {
    Next(Operation),
    Commit(Disposition),
    Closed,
}

#[must_use = "uncommitted checks retain their reservations"]
#[derive(Debug)]
pub struct Check {
    reservation: Reservation,
    attempt: AttemptId,
    worker: Option<WorkerId>,
    next: Step,
    sent: Option<u64>,
    sequence: u64,
    cancelling: bool,
    expected_result: Option<WorkerState>,
}

impl Supervisor {
    pub fn reserve_check(&mut self, run: RunId, attempt: AttemptId) -> Result<Check, ReserveError> {
        self.check_at(run, attempt, None, Operation::Start, false)
    }

    /// Reconstruct an already-issued attempt from an authoritative durable
    /// journal after restart. Never start it again: the Broker may already
    /// have launched or completed it even if no worker ID was persisted.
    /// The caller must exclusively own the attempt and restore any persisted
    /// cancellation intent. Missing Broker evidence is not proof of failure.
    /// Restore all issued attempts before admitting new work. Recovery may
    /// exceed the current slot limit; it does not authorize another launch.
    pub fn recover_check(
        &mut self,
        run: RunId,
        attempt: AttemptId,
        worker: Option<WorkerId>,
        cancelling: bool,
    ) -> Result<Check, ReserveError> {
        self.check_at(run, attempt, worker, Operation::Status, cancelling)
    }

    fn check_at(
        &mut self,
        run: RunId,
        attempt: AttemptId,
        worker: Option<WorkerId>,
        operation: Operation,
        cancelling: bool,
    ) -> Result<Check, ReserveError> {
        Ok(Check {
            reservation: self.reserve_inner(run, operation == Operation::Status)?,
            attempt,
            worker,
            next: Step::Next(operation),
            sent: None,
            sequence: 0,
            cancelling,
            expected_result: None,
        })
    }

    /// The callback must atomically accept the current attempt (or confirm its
    /// identical committed receipt). On failure retry here, not at worker.start.
    pub fn finish_check(
        &mut self,
        check: &mut Check,
        commit: impl FnOnce(Completion) -> bool,
    ) -> Result<(), Error> {
        let reservation = &check.reservation;
        let std::collections::btree_map::Entry::Occupied(entry) =
            self.active.entry(reservation.run_id)
        else {
            return Err(Error::Stale);
        };
        if !Arc::ptr_eq(entry.get(), &reservation.identity) {
            return Err(Error::Stale);
        }
        let Step::Commit(disposition) = check.next else {
            return Err(Error::NotFinished);
        };
        if !commit(Completion {
            run_id: reservation.run_id,
            attempt_id: check.attempt,
            worker_id: check.worker,
            disposition,
        }) {
            return Err(Error::NotCommitted);
        }
        let outcome = match disposition {
            Disposition::Passed | Disposition::Deferred => Outcome::Clean,
            _ => Outcome::Failed,
        };
        // The exclusive entry remains valid across the callback. A failed
        // or unwinding commit leaves it occupied; only a receipt frees it.
        entry.remove();
        if outcome == Outcome::Failed {
            self.outcome = outcome;
        }
        check.next = Step::Closed;
        Ok(())
    }
}

/// Canonical fixed-width identifier used by both ticket keys and Broker lookups.
pub(crate) fn hex_id(mut id: u128) -> [u8; 32] {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut digits = [0; 32];
    for digit in digits.iter_mut().rev() {
        *digit = HEX[(id & 0xf) as usize];
        id >>= 4;
    }
    digits
}

// Exactly 71 ASCII bytes, one allocation, no general-purpose formatting.
fn check_key(run: RunId, attempt: AttemptId) -> String {
    let mut key =
        b"00000000000000000000000000000000:00000000000000000000000000000000:check".to_vec();
    key[..32].copy_from_slice(&hex_id(run));
    key[33..65].copy_from_slice(&hex_id(attempt));
    String::from_utf8(key).expect("ASCII key")
}

impl Check {
    /// At most one current ticket per check. Caller enforces deadlines and
    /// backoff, and resolves a lost reply as Uncertain rather than guessing.
    pub fn take_request(&mut self) -> Option<Ticket> {
        let Step::Next(operation) = self.next else {
            return None;
        };
        if self.sent.is_some() {
            return None;
        }
        // Never wrap a ticket sequence or reuse an outstanding identity.
        // Exhaustion fails closed, leaving the reservation active.
        let sequence = self.sequence.checked_add(1)?;
        let target = match self.worker {
            Some(id) => Target::Worker(id),
            None => Target::Key(check_key(self.reservation.run_id, self.attempt)),
        };
        // Reuse the admission identity rather than allocating an Arc for
        // every status/result round trip. The sequence distinguishes tickets.
        self.sequence = sequence;
        self.sent = Some(sequence);
        Some(Ticket {
            identity: Arc::clone(&self.reservation.identity),
            sequence,
            operation,
            target,
        })
    }

    /// An explicit cancellation is separate from supervisor shutdown.
    /// Retire the outstanding ticket: its late response cannot supersede us.
    pub fn request_cancel(&mut self) {
        let Step::Next(operation) = self.next else {
            return;
        };
        if self.cancelling || operation == Operation::Result {
            return;
        }
        self.cancelling = true;
        self.next = if operation == Operation::Start && self.sent.is_none() {
            Step::Commit(Disposition::Cancelled)
        } else {
            Step::Next(Operation::Cancel)
        };
        self.sent = None;
    }

    /// Invalid replies leave the outstanding ticket and reservation intact.
    pub fn receive(&mut self, ticket: &Ticket, reply: Reply) -> Result<(), Error> {
        if self.sent != Some(ticket.sequence)
            || !Arc::ptr_eq(&self.reservation.identity, &ticket.identity)
        {
            return Err(Error::Stale);
        }
        let op = ticket.operation;
        let mut worker = self.worker;
        let mut expected_result = self.expected_result;
        if let Reply::Report(id, _) | Reply::CancelAck(id, _) = reply {
            if worker.is_some_and(|known| known != id) {
                return Err(Error::WrongWorker);
            }
            worker = Some(id);
        }
        use Operation::{Cancel, Result as Fetch, Start, Status};
        use Step::{Commit, Next};
        let next = match reply {
            Reply::Uncertain => Next(if op == Fetch { Fetch } else { Status }),
            Reply::StartRefused(Refusal::Admission) if op == Start => Commit(Disposition::Deferred),
            Reply::StartRefused(reason) if op == Start => Commit(Disposition::Refused(reason)),
            Reply::CancelAck(_, accepted) if op == Cancel => {
                expected_result = accepted.then_some(WorkerState::Cancelled(None));
                Next(Fetch)
            }
            Reply::Report(_, state) if op != Cancel => {
                if let Some(expected) = expected_result
                    && expected != state
                    && !matches!(
                        (expected, state),
                        (
                            WorkerState::Cancelled(None),
                            WorkerState::Cancelled(Some(_))
                        ) | (
                            // The pinned Broker marks a launch exception as
                            // failed without an exit code, even after cancel.
                            WorkerState::Cancelled(None),
                            WorkerState::Failed(None)
                        )
                    )
                {
                    return Err(Error::WrongReply);
                }
                match state {
                    // A concurrent cancellation can report an already-cancelled
                    // worker before its container removal fails and rolls back.
                    // A negative acknowledgement is not proof of terminal state.
                    WorkerState::Running
                        if op == Fetch && self.cancelling && expected_result.is_none() =>
                    {
                        Next(Cancel)
                    }
                    WorkerState::Running if op == Fetch => return Err(Error::WrongReply),
                    WorkerState::Running => Next(if self.cancelling { Cancel } else { Status }),
                    // Without a successful cancellation acknowledgement this
                    // state is provisional: Broker may roll back to running
                    // if removing the container fails.
                    WorkerState::Cancelled(None) => Next(if expected_result.is_some() {
                        Fetch
                    } else {
                        Status
                    }),
                    _ if op == Status => {
                        expected_result = Some(state);
                        Next(Fetch)
                    }
                    WorkerState::Done => Commit(Disposition::Passed),
                    WorkerState::Failed(code) => Commit(Disposition::Failed(code)),
                    WorkerState::Cancelled(Some(_)) => Commit(Disposition::Cancelled),
                }
            }
            _ => return Err(Error::WrongReply),
        };
        self.next = next;
        self.worker = worker;
        self.expected_result = expected_result;
        self.sent = None;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn canonical_hex_matches_wire_format_for_all_nibbles() {
        for digit in 0..16u128 {
            for shift in (0..128).step_by(4) {
                let id = digit << shift;
                assert_eq!(&hex_id(id), format!("{id:032x}").as_bytes());
                assert_eq!(check_key(id, !id), format!("{id:032x}:{:032x}:check", !id));
            }
        }
    }

    #[test]
    fn panicking_or_rejected_commit_keeps_reservation_until_retry() {
        let mut supervisor = Supervisor::new(1.try_into().unwrap());
        let mut check = supervisor.reserve_check(10, 11).unwrap();
        let start = check.take_request().unwrap();
        check
            .receive(&start, Reply::Report(5, WorkerState::Done))
            .unwrap();
        let unwind = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _ = supervisor.finish_check(&mut check, |_| panic!("journal unavailable"));
        }));
        assert!(unwind.is_err());
        assert_eq!(supervisor.in_flight(), 1);
        assert_eq!(
            supervisor.finish_check(&mut check, |_| false),
            Err(Error::NotCommitted)
        );
        assert_eq!(supervisor.in_flight(), 1);
        supervisor.finish_check(&mut check, |_| true).unwrap();
        assert_eq!(supervisor.in_flight(), 0);
        assert_eq!(
            supervisor.finish_check(&mut check, |_| panic!("stale callback")),
            Err(Error::Stale)
        );
    }

    #[test]
    fn direct_key_encoding_matches_format_for_every_nibble() {
        let values = [0, 1, 15, 16, 1 << 127, u128::MAX];
        for run in values {
            for attempt in values {
                assert_eq!(
                    check_key(run, attempt),
                    format!("{run:032x}:{attempt:032x}:check")
                );
            }
        }
        for position in 0..32 {
            for digit in 0..16u128 {
                let value = digit << (position * 4);
                assert_eq!(
                    check_key(value, !value),
                    format!("{value:032x}:{:032x}:check", !value)
                );
            }
        }
    }

    #[test]
    fn unresolved_ticket_keys_keep_exact_format_after_lost_start() {
        let mut supervisor = Supervisor::new(1.try_into().unwrap());
        let mut check = supervisor.reserve_check(1, u128::MAX).unwrap();
        let start = check.take_request().unwrap();
        let Target::Key(key) = start.target() else {
            panic!("start must use its key");
        };
        assert_eq!(
            key,
            "00000000000000000000000000000001:ffffffffffffffffffffffffffffffff:check"
        );
        check.receive(&start, Reply::Uncertain).unwrap();
        let status = check.take_request().unwrap();
        assert_eq!(status.operation(), Operation::Status);
        assert_eq!(status.target(), start.target());
    }

    #[test]
    fn ticket_sequence_reuses_admission_identity_without_accepting_stale_replies() {
        let mut supervisor = Supervisor::new(1.try_into().unwrap());
        let mut check = supervisor.reserve_check(10, 11).unwrap();
        let start = check.take_request().unwrap();
        check
            .receive(&start, Reply::Report(5, WorkerState::Running))
            .unwrap();
        let status = check.take_request().unwrap();
        assert!(Arc::ptr_eq(&start.identity, &status.identity));
        assert_ne!(start.sequence, status.sequence);
        assert_eq!(
            check.receive(&start, Reply::Report(5, WorkerState::Done)),
            Err(Error::Stale)
        );
        check.receive(&status, Reply::Uncertain).unwrap();
        let next = check.take_request().unwrap();
        assert_eq!(
            check.receive(&status, Reply::Report(5, WorkerState::Done)),
            Err(Error::Stale)
        );
        check
            .receive(&next, Reply::Report(5, WorkerState::Done))
            .unwrap();
        let result = check.take_request().unwrap();
        check
            .receive(&result, Reply::Report(5, WorkerState::Done))
            .unwrap();
        supervisor.finish_check(&mut check, |_| true).unwrap();
        assert_eq!(supervisor.in_flight(), 0);
    }

    #[test]
    fn exhausted_ticket_sequence_never_wraps_or_releases_slot() {
        let mut supervisor = Supervisor::new(1.try_into().unwrap());
        let mut check = supervisor.reserve_check(10, 11).unwrap();
        let start = check.take_request().unwrap();
        check
            .receive(&start, Reply::Report(5, WorkerState::Running))
            .unwrap();
        check.sequence = u64::MAX;
        assert!(check.take_request().is_none());
        assert_eq!(
            check.receive(&start, Reply::Report(5, WorkerState::Done)),
            Err(Error::Stale)
        );
        supervisor.request_stop();
        assert_eq!(supervisor.in_flight(), 1);
        assert_eq!(supervisor.exit_outcome(), None);
    }

    #[test]
    fn negative_cancel_ack_can_recover_after_concurrent_cancel_rollback() {
        let mut supervisor = Supervisor::new(1.try_into().unwrap());
        let mut check = supervisor.reserve_check(10, 11).unwrap();
        let start = check.take_request().unwrap();
        check
            .receive(&start, Reply::Report(5, WorkerState::Running))
            .unwrap();

        check.request_cancel();
        let cancel = check.take_request().unwrap();
        assert_eq!(cancel.operation(), Operation::Cancel);
        check.receive(&cancel, Reply::CancelAck(5, false)).unwrap();

        let result = check.take_request().unwrap();
        assert_eq!(result.operation(), Operation::Result);
        check
            .receive(&result, Reply::Report(5, WorkerState::Running))
            .unwrap();
        assert_eq!(supervisor.in_flight(), 1);
        assert_eq!(
            supervisor.finish_check(&mut check, |_| panic!()),
            Err(Error::NotFinished)
        );

        let retry = check.take_request().unwrap();
        assert_eq!(retry.operation(), Operation::Cancel);
        assert_eq!(retry.target(), &Target::Worker(5));
        check.receive(&retry, Reply::CancelAck(5, true)).unwrap();
        let result = check.take_request().unwrap();
        assert_eq!(
            check.receive(&result, Reply::Report(5, WorkerState::Running)),
            Err(Error::WrongReply)
        );
        check
            .receive(&result, Reply::Report(5, WorkerState::Cancelled(Some(137))))
            .unwrap();
        supervisor
            .finish_check(&mut check, |receipt| {
                receipt.disposition == Disposition::Cancelled
            })
            .unwrap();
        assert_eq!(supervisor.in_flight(), 0);
    }
}

#[cfg(test)]
mod provisional_cancel_tests {
    use super::*;

    #[test]
    fn observed_cancel_without_exit_can_roll_back() {
        for cancelling in [false, true] {
            let mut supervisor = Supervisor::new(1.try_into().unwrap());
            let mut check = supervisor.reserve_check(10, 11).unwrap();
            let start = check.take_request().unwrap();
            check
                .receive(&start, Reply::Report(5, WorkerState::Running))
                .unwrap();
            if cancelling {
                check.request_cancel();
                let cancel = check.take_request().unwrap();
                check.receive(&cancel, Reply::CancelAck(5, false)).unwrap();
            }
            let pending = check.take_request().unwrap();
            check
                .receive(&pending, Reply::Report(5, WorkerState::Cancelled(None)))
                .unwrap();
            assert_eq!(supervisor.in_flight(), 1);
            let status = check.take_request().unwrap();
            assert_eq!(status.operation(), Operation::Status);
            check
                .receive(&status, Reply::Report(5, WorkerState::Running))
                .unwrap();
            let next = check.take_request().unwrap();
            assert_eq!(
                next.operation(),
                if cancelling {
                    Operation::Cancel
                } else {
                    Operation::Status
                }
            );
            assert_eq!(next.target(), &Target::Worker(5));
            assert_eq!(
                supervisor.finish_check(&mut check, |_| panic!()),
                Err(Error::NotFinished)
            );
        }
    }

    #[test]
    fn provisional_cancel_can_be_confirmed_without_relaunch() {
        let mut supervisor = Supervisor::new(1.try_into().unwrap());
        let mut check = supervisor.reserve_check(10, 11).unwrap();
        let start = check.take_request().unwrap();
        check
            .receive(&start, Reply::Report(5, WorkerState::Cancelled(None)))
            .unwrap();
        let status = check.take_request().unwrap();
        assert_eq!(status.operation(), Operation::Status);
        let state = WorkerState::Cancelled(Some(137));
        check.receive(&status, Reply::Report(5, state)).unwrap();
        let result = check.take_request().unwrap();
        assert_eq!(result.operation(), Operation::Result);
        check.receive(&result, Reply::Report(5, state)).unwrap();
        supervisor
            .finish_check(&mut check, |r| r.disposition == Disposition::Cancelled)
            .unwrap();
        assert_eq!(supervisor.in_flight(), 0);
    }
}
