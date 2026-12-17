#![forbid(unsafe_code)]
//! Process-local reservation and graceful drain for an experimental worker
//! dispatcher. The caller owns authorization, resource checks and execution.

use std::{
    collections::{BTreeMap, btree_map::Entry},
    num::NonZeroUsize,
    sync::Arc,
};

/// Identity of a run the caller has already selected.
pub type RunId = u128;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Phase {
    Recovering,
    Running,
    Draining,
    Stopped,
}

/// "Clean" means no dispatch failure was reported, not successful verification.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Outcome {
    Clean,
    Failed,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ReserveError {
    Recovering,
    RecoveryClosed,
    Stopping,
    AlreadyReserved,
    SlotsFull,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct UnknownReservation;

/// A process-local binding between one admission and its completion. Different
/// admissions of the same run ID never share an identity.
#[must_use = "use the reservation to report completion"]
#[derive(Debug)]
pub struct Reservation {
    run_id: RunId,
    identity: Arc<()>,
}

impl Reservation {
    pub fn run_id(&self) -> RunId {
        self.run_id
    }
}

pub struct Supervisor {
    slot_limit: NonZeroUsize,
    stop_requested: bool,
    recovery_pending: bool,
    outcome: Outcome,
    active: BTreeMap<RunId, Arc<()>>,
}

impl Supervisor {
    pub fn new(slot_limit: NonZeroUsize) -> Self {
        Self {
            slot_limit,
            stop_requested: false,
            recovery_pending: false,
            outcome: Outcome::Clean,
            active: BTreeMap::new(),
        }
    }

    /// Restart path: reject new admissions until the authoritative journal
    /// has been enumerated and all issued attempts have been reconstructed.
    pub fn recovering(slot_limit: NonZeroUsize) -> Self {
        Self {
            recovery_pending: true,
            ..Self::new(slot_limit)
        }
    }

    /// The caller attests that journal enumeration and reconstruction
    /// completed successfully. Never call this on partial or failed recovery.
    pub fn finish_recovery(&mut self) {
        self.recovery_pending = false;
    }

    pub fn phase(&self) -> Phase {
        match (
            self.stop_requested,
            self.recovery_pending,
            self.active.is_empty(),
        ) {
            (false, true, _) => Phase::Recovering,
            (false, false, _) => Phase::Running,
            (true, false, true) => Phase::Stopped,
            (true, _, _) => Phase::Draining,
        }
    }

    pub fn in_flight(&self) -> usize {
        self.active.len()
    }

    /// Reserve before starting work. This is a slot bound, not an authorization
    /// or a substitute for the Broker's independent resource admission.
    pub fn reserve(&mut self, run_id: RunId) -> Result<Reservation, ReserveError> {
        self.reserve_inner(run_id, false)
    }

    // Recovery accounts for work that was already issued before restart.
    // A lower current slot limit must not make those attempts invisible.
    fn reserve_inner(
        &mut self,
        run_id: RunId,
        recovering: bool,
    ) -> Result<Reservation, ReserveError> {
        // A stop requested during recovery must still account for issued
        // attempts before drain can finish. It never authorizes fresh work.
        if self.stop_requested && !(recovering && self.recovery_pending) {
            return Err(ReserveError::Stopping);
        }
        if self.recovery_pending && !recovering {
            return Err(ReserveError::Recovering);
        }
        // Only the explicit restart constructor opens recovery. A cold
        // supervisor must not begin a partial enumeration with admission open.
        if recovering && !self.recovery_pending {
            return Err(ReserveError::RecoveryClosed);
        }
        let full = !recovering && self.active.len() >= self.slot_limit.get();
        match self.active.entry(run_id) {
            Entry::Occupied(_) => Err(ReserveError::AlreadyReserved),
            Entry::Vacant(_) if full => Err(ReserveError::SlotsFull),
            Entry::Vacant(entry) => {
                let identity = Arc::new(());
                entry.insert(Arc::clone(&identity));
                Ok(Reservation { run_id, identity })
            }
        }
    }

    /// Prevent new reservations. Already reserved work is not cancelled.
    pub fn request_stop(&mut self) {
        self.stop_requested = true;
    }

    /// Report that this dispatch has ended, or could definitively not start.
    /// Dropping the reservation does not report completion.
    pub fn complete(
        &mut self,
        reservation: &Reservation,
        outcome: Outcome,
    ) -> Result<(), UnknownReservation> {
        match self.active.entry(reservation.run_id) {
            Entry::Occupied(entry) if Arc::ptr_eq(entry.get(), &reservation.identity) => {
                entry.remove();
                if outcome == Outcome::Failed {
                    self.outcome = outcome;
                }
                Ok(())
            }
            _ => Err(UnknownReservation),
        }
    }

    /// The aggregate is final only after shutdown and drain.
    pub fn exit_outcome(&self) -> Option<Outcome> {
        (self.phase() == Phase::Stopped).then_some(self.outcome)
    }
}

pub mod broker;
pub mod check;

#[cfg(test)]
mod recovery_gate_tests {
    use super::*;
    use crate::check::{Operation, Reply, WorkerState};

    #[test]
    fn recovery_gate_blocks_admission_until_enumeration_is_complete() {
        let mut supervisor = Supervisor::recovering(2.try_into().unwrap());
        assert_eq!(supervisor.phase(), Phase::Recovering);
        assert_eq!(supervisor.reserve(1).unwrap_err(), ReserveError::Recovering);
        assert_eq!(
            supervisor.reserve_check(1, 2).unwrap_err(),
            ReserveError::Recovering
        );
        let mut recovered = supervisor.recover_check(3, 4, Some(5), false).unwrap();
        assert_eq!(supervisor.reserve(1).unwrap_err(), ReserveError::Recovering);
        assert_eq!(
            recovered.take_request().unwrap().operation(),
            Operation::Status
        );
        supervisor.finish_recovery();
        assert_eq!(supervisor.phase(), Phase::Running);
        assert!(supervisor.reserve(1).is_ok());
        assert_eq!(supervisor.reserve(6).unwrap_err(), ReserveError::SlotsFull);
    }

    #[test]
    fn cold_supervisor_cannot_begin_partial_recovery() {
        let mut cold = Supervisor::new(2.try_into().unwrap());
        assert_eq!(
            cold.recover_check(1, 2, Some(3), false).unwrap_err(),
            ReserveError::RecoveryClosed
        );
        assert_eq!(cold.in_flight(), 0);
        assert!(cold.reserve(4).is_ok());
    }

    #[test]
    fn recovery_is_sealed_before_fresh_admission() {
        let mut restarted = Supervisor::recovering(2.try_into().unwrap());
        let _issued = restarted.recover_check(1, 2, Some(3), false).unwrap();
        restarted.finish_recovery();
        assert_eq!(
            restarted.recover_check(4, 5, None, false).unwrap_err(),
            ReserveError::RecoveryClosed
        );
        let _fresh = restarted.reserve(6).unwrap();
        assert_eq!(restarted.in_flight(), 2);

        let mut cold = Supervisor::new(1.try_into().unwrap());
        let fresh = cold.reserve(1).unwrap();
        cold.complete(&fresh, Outcome::Clean).unwrap();
        assert_eq!(
            cold.recover_check(2, 3, None, false).unwrap_err(),
            ReserveError::RecoveryClosed
        );
        assert_eq!(cold.in_flight(), 0);
    }

    #[test]
    fn stop_during_recovery_never_reports_clean_before_journal_enumeration() {
        let mut supervisor = Supervisor::recovering(1.try_into().unwrap());
        supervisor.request_stop();
        assert_eq!(supervisor.phase(), Phase::Draining);
        assert_eq!(supervisor.exit_outcome(), None);
        assert_eq!(supervisor.reserve(1).unwrap_err(), ReserveError::Stopping);
        let mut recovered = supervisor.recover_check(3, 4, Some(5), false).unwrap();
        let status = recovered.take_request().unwrap();
        recovered
            .receive(&status, Reply::Report(5, WorkerState::Done))
            .unwrap();
        let result = recovered.take_request().unwrap();
        recovered
            .receive(&result, Reply::Report(5, WorkerState::Done))
            .unwrap();
        supervisor.finish_check(&mut recovered, |_| true).unwrap();
        assert_eq!(supervisor.in_flight(), 0);
        assert_eq!(supervisor.exit_outcome(), None);
        supervisor.finish_recovery();
        assert_eq!(supervisor.phase(), Phase::Stopped);
        assert_eq!(supervisor.exit_outcome(), Some(Outcome::Clean));
        assert_eq!(
            supervisor.recover_check(6, 7, None, false).unwrap_err(),
            ReserveError::Stopping
        );
    }
}
