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
    outcome: Outcome,
    active: BTreeMap<RunId, Arc<()>>,
}

impl Supervisor {
    pub fn new(slot_limit: NonZeroUsize) -> Self {
        Self {
            slot_limit,
            stop_requested: false,
            outcome: Outcome::Clean,
            active: BTreeMap::new(),
        }
    }

    pub fn phase(&self) -> Phase {
        match (self.stop_requested, self.active.is_empty()) {
            (false, _) => Phase::Running,
            (true, false) => Phase::Draining,
            (true, true) => Phase::Stopped,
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
        if self.stop_requested {
            return Err(ReserveError::Stopping);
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
