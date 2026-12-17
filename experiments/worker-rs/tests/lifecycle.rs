use std::{collections::VecDeque, num::NonZeroUsize};

use mcp_lab_worker_lifecycle::{
    Outcome, Phase, Reservation, ReserveError, Supervisor, UnknownReservation,
};

fn supervisor(slots: usize) -> Supervisor {
    Supervisor::new(NonZeroUsize::new(slots).unwrap())
}

#[test]
fn finite_slots_bound_deterministic_waves_of_in_memory_work() {
    let mut dispatcher = supervisor(2);
    let mut waiting = VecDeque::from([1, 2, 3, 4, 5]);
    let mut pending = VecDeque::<Reservation>::new();
    let mut completed = Vec::new();
    let mut waves = Vec::new();

    while !waiting.is_empty() || !pending.is_empty() {
        while let Some(&run_id) = waiting.front() {
            match dispatcher.reserve(run_id) {
                Ok(reservation) => {
                    waiting.pop_front();
                    pending.push_back(reservation);
                }
                Err(ReserveError::SlotsFull) => break,
                Err(other) => panic!("unexpected admission refusal: {other:?}"),
            }
        }
        waves.push(pending.len());
        assert_eq!(dispatcher.in_flight(), pending.len());
        assert_eq!(dispatcher.phase(), Phase::Running);

        // The entire synthetic job is accepting and returning its reservation.
        let reservation = pending.pop_front().unwrap();
        completed.push(reservation.run_id());
        dispatcher.complete(&reservation, Outcome::Clean).unwrap();
    }

    assert_eq!(waves, [2, 2, 2, 2, 1]);
    assert_eq!(completed, [1, 2, 3, 4, 5]);
    assert_eq!(dispatcher.exit_outcome(), None);
    dispatcher.request_stop();
    assert_eq!(dispatcher.exit_outcome(), Some(Outcome::Clean));
}

#[test]
fn stop_refuses_work_even_with_spare_slots_and_waits_for_last_completion() {
    let mut dispatcher = supervisor(3);
    let a = dispatcher.reserve(1).unwrap();
    let b = dispatcher.reserve(2).unwrap();
    dispatcher.request_stop();
    dispatcher.request_stop();

    assert_eq!(dispatcher.phase(), Phase::Draining);
    assert_eq!(dispatcher.in_flight(), 2);
    assert_eq!(dispatcher.reserve(3).unwrap_err(), ReserveError::Stopping);
    assert_eq!(dispatcher.exit_outcome(), None);

    // Completion order is independent of dispatch order.
    dispatcher.complete(&b, Outcome::Failed).unwrap();
    assert_eq!(dispatcher.phase(), Phase::Draining);
    assert_eq!(dispatcher.in_flight(), 1);
    assert_eq!(dispatcher.reserve(3).unwrap_err(), ReserveError::Stopping);
    assert_eq!(dispatcher.exit_outcome(), None);
    dispatcher.complete(&a, Outcome::Clean).unwrap();
    assert_eq!(dispatcher.phase(), Phase::Stopped);
    assert_eq!(dispatcher.in_flight(), 0);
    assert_eq!(dispatcher.reserve(3).unwrap_err(), ReserveError::Stopping);
    assert_eq!(dispatcher.exit_outcome(), Some(Outcome::Failed));
}

#[test]
fn idle_stop_is_immediate_and_idempotent() {
    let mut dispatcher = supervisor(1);
    assert_eq!(dispatcher.phase(), Phase::Running);
    assert_eq!(dispatcher.exit_outcome(), None);

    dispatcher.request_stop();
    dispatcher.request_stop();
    assert_eq!(dispatcher.phase(), Phase::Stopped);
    assert_eq!(dispatcher.in_flight(), 0);
    assert_eq!(dispatcher.exit_outcome(), Some(Outcome::Clean));
    assert_eq!(dispatcher.reserve(1).unwrap_err(), ReserveError::Stopping);
}

#[test]
fn duplicate_and_foreign_completions_cannot_release_a_reused_run_id() {
    let mut dispatcher = supervisor(2);
    let original = dispatcher.reserve(1).unwrap();
    assert_eq!(
        dispatcher.reserve(1).unwrap_err(),
        ReserveError::AlreadyReserved
    );
    dispatcher.complete(&original, Outcome::Clean).unwrap();
    assert_eq!(
        dispatcher.complete(&original, Outcome::Failed),
        Err(UnknownReservation)
    );

    let retry = dispatcher.reserve(1).unwrap();
    let mut other = supervisor(2);
    let foreign = other.reserve(1).unwrap();
    for wrong in [&original, &foreign] {
        assert_eq!(
            dispatcher.complete(wrong, Outcome::Failed),
            Err(UnknownReservation)
        );
        assert_eq!(dispatcher.in_flight(), 1);
    }

    dispatcher.request_stop();
    dispatcher.complete(&retry, Outcome::Clean).unwrap();
    assert_eq!(
        dispatcher.complete(&retry, Outcome::Failed),
        Err(UnknownReservation)
    );
    assert_eq!(dispatcher.exit_outcome(), Some(Outcome::Clean));
    assert_eq!(other.in_flight(), 1);
    other.complete(&foreign, Outcome::Clean).unwrap();
}

#[test]
fn failed_dispatch_releases_its_slot_and_still_affects_exit() {
    let mut dispatcher = supervisor(1);
    let did_not_start = dispatcher.reserve(1).unwrap();
    dispatcher
        .complete(&did_not_start, Outcome::Failed)
        .unwrap();
    assert_eq!(dispatcher.in_flight(), 0);
    assert_eq!(dispatcher.phase(), Phase::Running);
    let later = dispatcher.reserve(2).unwrap();
    dispatcher.complete(&later, Outcome::Clean).unwrap();
    dispatcher.request_stop();
    assert_eq!(dispatcher.exit_outcome(), Some(Outcome::Failed));
}

#[test]
fn losing_the_completion_handle_does_not_report_drain() {
    let mut dispatcher = supervisor(1);
    drop(dispatcher.reserve(1).unwrap());
    dispatcher.request_stop();
    assert_eq!(dispatcher.in_flight(), 1);
    assert_eq!(dispatcher.phase(), Phase::Draining);
    assert_eq!(dispatcher.exit_outcome(), None);
}
