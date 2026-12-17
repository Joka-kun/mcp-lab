use mcp_lab_worker_lifecycle::{
    Outcome, Phase, ReserveError, Supervisor,
    check::{
        Check, Completion, Disposition, Error, Operation, Refusal, Reply, Target, Ticket,
        WorkerState,
    },
};
use std::num::NonZeroI32;

fn supervisor() -> Supervisor {
    Supervisor::new(1.try_into().unwrap())
}

fn request(check: &mut Check, operation: Operation, target: &Target) -> Ticket {
    let ticket = check.take_request().unwrap();
    assert_eq!(ticket.operation(), operation);
    assert_eq!(ticket.target(), target);
    assert!(check.take_request().is_none());
    ticket
}

fn start(check: &mut Check) -> Ticket {
    request(check, Operation::Start, &key())
}

fn key() -> Target {
    Target::Key("0000000000000000000000000000000a:0000000000000000000000000000000b:check".into())
}

#[test]
fn synchronous_check_keeps_reservation_until_journal_commit() {
    let mut dispatcher = supervisor();
    let mut check = dispatcher.reserve_check(10, 11).unwrap();
    dispatcher.request_stop();
    assert_eq!(dispatcher.phase(), Phase::Draining);
    let first = start(&mut check);
    check
        .receive(&first, Reply::Report(2, WorkerState::Done))
        .unwrap();
    let expected = Completion {
        run_id: 10,
        attempt_id: 11,
        worker_id: Some(2),
        disposition: Disposition::Passed,
    };
    assert_eq!(
        dispatcher.finish_check(&mut check, |result| {
            assert_eq!(result, expected);
            false
        }),
        Err(Error::NotCommitted)
    );
    assert_eq!(dispatcher.in_flight(), 1);
    assert!(check.take_request().is_none());
    assert_eq!(dispatcher.exit_outcome(), None);
    assert_eq!(check.receive(&first, Reply::Uncertain), Err(Error::Stale));
    dispatcher
        .finish_check(&mut check, |result| result == expected)
        .unwrap();
    assert_eq!(dispatcher.exit_outcome(), Some(Outcome::Clean));
    assert_eq!(
        dispatcher.finish_check(&mut check, |_| panic!()),
        Err(Error::Stale)
    );
}

#[test]
fn recovered_attempt_looks_up_original_key_and_commits_only_after_result() {
    let mut previous = supervisor();
    let mut original = previous.reserve_check(10, 11).unwrap();
    let old_ticket = start(&mut original);

    let mut dispatcher = Supervisor::recovering(1.try_into().unwrap());
    let mut recovered = dispatcher.recover_check(10, 11, None, false).unwrap();
    assert_eq!(
        dispatcher.recover_check(10, 11, None, false).unwrap_err(),
        ReserveError::AlreadyReserved
    );
    dispatcher.finish_recovery();
    let lookup = request(&mut recovered, Operation::Status, &key());
    assert_eq!(
        recovered.receive(&old_ticket, Reply::Report(8, WorkerState::Done)),
        Err(Error::Stale)
    );
    recovered.receive(&lookup, Reply::Uncertain).unwrap();
    let lookup = request(&mut recovered, Operation::Status, &key());
    recovered
        .receive(&lookup, Reply::Report(8, WorkerState::Done))
        .unwrap();
    let result = request(&mut recovered, Operation::Result, &Target::Worker(8));
    recovered
        .receive(&result, Reply::Report(8, WorkerState::Done))
        .unwrap();
    dispatcher.request_stop();
    assert_eq!(
        dispatcher.finish_check(&mut recovered, |_| false),
        Err(Error::NotCommitted)
    );
    assert_eq!(dispatcher.in_flight(), 1);
    dispatcher
        .finish_check(&mut recovered, |receipt| {
            receipt.run_id == 10
                && receipt.attempt_id == 11
                && receipt.worker_id == Some(8)
                && receipt.disposition == Disposition::Passed
        })
        .unwrap();
    assert_eq!(dispatcher.exit_outcome(), Some(Outcome::Clean));
}

#[test]
fn recovered_cancellation_reconciles_known_worker_before_retry() {
    let mut dispatcher = Supervisor::recovering(1.try_into().unwrap());
    let mut recovered = dispatcher.recover_check(10, 11, Some(8), true).unwrap();
    dispatcher.finish_recovery();
    let status = request(&mut recovered, Operation::Status, &Target::Worker(8));
    assert_eq!(
        recovered.receive(&status, Reply::Report(9, WorkerState::Running)),
        Err(Error::WrongWorker)
    );
    recovered
        .receive(&status, Reply::Report(8, WorkerState::Running))
        .unwrap();
    let cancel = request(&mut recovered, Operation::Cancel, &Target::Worker(8));
    recovered
        .receive(&cancel, Reply::CancelAck(8, true))
        .unwrap();
    let result = request(&mut recovered, Operation::Result, &Target::Worker(8));
    recovered
        .receive(&result, Reply::Report(8, WorkerState::Cancelled(None)))
        .unwrap();
    assert_eq!(dispatcher.in_flight(), 1);
    let result = request(&mut recovered, Operation::Result, &Target::Worker(8));
    recovered
        .receive(&result, Reply::Report(8, WorkerState::Cancelled(Some(137))))
        .unwrap();
    dispatcher
        .finish_check(&mut recovered, |r| r.disposition == Disposition::Cancelled)
        .unwrap();
    assert_eq!(dispatcher.in_flight(), 0);
}

#[test]
fn recovered_attempts_above_reduced_capacity_block_new_launches() {
    let mut dispatcher = Supervisor::recovering(1.try_into().unwrap());
    let mut first = dispatcher.recover_check(10, 11, Some(8), false).unwrap();
    let mut second = dispatcher.recover_check(12, 13, Some(9), false).unwrap();
    assert_eq!(dispatcher.in_flight(), 2);
    assert_eq!(
        dispatcher.recover_check(10, 99, None, false).unwrap_err(),
        ReserveError::AlreadyReserved
    );
    dispatcher.finish_recovery();
    for (check, worker) in [(&mut first, 8), (&mut second, 9)] {
        assert_eq!(
            dispatcher.reserve_check(20, 21).unwrap_err(),
            ReserveError::SlotsFull
        );
        assert_eq!(dispatcher.reserve(20).unwrap_err(), ReserveError::SlotsFull);
        let status = request(check, Operation::Status, &Target::Worker(worker));
        check
            .receive(&status, Reply::Report(worker, WorkerState::Done))
            .unwrap();
        let result = request(check, Operation::Result, &Target::Worker(worker));
        check
            .receive(&result, Reply::Report(worker, WorkerState::Done))
            .unwrap();
        assert_eq!(
            dispatcher.finish_check(check, |_| false),
            Err(Error::NotCommitted)
        );
        assert_eq!(dispatcher.reserve(20).unwrap_err(), ReserveError::SlotsFull);
        dispatcher.finish_check(check, |_| true).unwrap();
    }
    assert_eq!(dispatcher.in_flight(), 0);
    let mut fresh = dispatcher.reserve_check(20, 21).unwrap();
    assert_eq!(fresh.take_request().unwrap().operation(), Operation::Start);
}

#[test]
fn recovery_respects_shutdown_and_drain_tracks_all_issued_attempts() {
    let mut dispatcher = Supervisor::recovering(1.try_into().unwrap());
    let mut first = dispatcher.recover_check(10, 11, Some(8), false).unwrap();
    let mut second = dispatcher.recover_check(12, 13, Some(9), false).unwrap();
    dispatcher.finish_recovery();
    dispatcher.request_stop();
    assert_eq!(
        dispatcher.recover_check(14, 15, None, false).unwrap_err(),
        ReserveError::Stopping
    );
    for (check, worker) in [(&mut first, 8), (&mut second, 9)] {
        assert_eq!(dispatcher.phase(), Phase::Draining);
        assert_eq!(dispatcher.exit_outcome(), None);
        let status = request(check, Operation::Status, &Target::Worker(worker));
        check
            .receive(&status, Reply::Report(worker, WorkerState::Done))
            .unwrap();
        let result = request(check, Operation::Result, &Target::Worker(worker));
        check
            .receive(&result, Reply::Report(worker, WorkerState::Done))
            .unwrap();
        dispatcher.finish_check(check, |_| true).unwrap();
    }
    assert_eq!(dispatcher.phase(), Phase::Stopped);
    assert_eq!(dispatcher.exit_outcome(), Some(Outcome::Clean));
}

#[test]
fn lost_start_and_poll_reconcile_without_relaunch() {
    let mut dispatcher = supervisor();
    let mut check = dispatcher.reserve_check(10, 11).unwrap();
    let first = start(&mut check);
    check.receive(&first, Reply::Uncertain).unwrap();
    let lookup = request(&mut check, Operation::Status, &key());
    check
        .receive(&lookup, Reply::Report(8, WorkerState::Running))
        .unwrap();
    let poll = request(&mut check, Operation::Status, &Target::Worker(8));
    check.receive(&poll, Reply::Uncertain).unwrap();
    let poll = request(&mut check, Operation::Status, &Target::Worker(8));
    assert_eq!(
        check.receive(&poll, Reply::Report(9, WorkerState::Done)),
        Err(Error::WrongWorker)
    );
    assert_eq!(
        check.receive(&poll, Reply::StartRefused(Refusal::Admission)),
        Err(Error::WrongReply)
    );
    assert_eq!(
        dispatcher.finish_check(&mut check, |_| panic!()),
        Err(Error::NotFinished)
    );
    let failed = WorkerState::Failed(NonZeroI32::new(124));
    check.receive(&poll, Reply::Report(8, failed)).unwrap();
    let result = request(&mut check, Operation::Result, &Target::Worker(8));
    assert_eq!(
        check.receive(&result, Reply::Report(8, WorkerState::Done)),
        Err(Error::WrongReply)
    );
    check.receive(&result, Reply::Uncertain).unwrap();
    let result = request(&mut check, Operation::Result, &Target::Worker(8));
    check.receive(&result, Reply::Report(8, failed)).unwrap();
    dispatcher
        .finish_check(&mut check, |r| {
            r.disposition == Disposition::Failed(NonZeroI32::new(124))
        })
        .unwrap();
    dispatcher.request_stop();
    assert_eq!(dispatcher.exit_outcome(), Some(Outcome::Failed));
}

#[test]
fn cancellation_overtakes_launch_and_waits_for_an_exit() {
    let mut dispatcher = supervisor();
    let mut check = dispatcher.reserve_check(10, 11).unwrap();
    let first = start(&mut check);
    check.request_cancel();
    let cancel = request(&mut check, Operation::Cancel, &key());
    check.request_cancel();
    assert_eq!(
        check.receive(&first, Reply::Report(40, WorkerState::Done)),
        Err(Error::Stale)
    );
    check.receive(&cancel, Reply::CancelAck(40, true)).unwrap();
    let poll = request(&mut check, Operation::Result, &Target::Worker(40));
    assert_eq!(
        check.receive(&poll, Reply::Report(40, WorkerState::Done)),
        Err(Error::WrongReply)
    );
    check
        .receive(&poll, Reply::Report(40, WorkerState::Cancelled(None)))
        .unwrap();
    assert_eq!(
        dispatcher.finish_check(&mut check, |_| panic!()),
        Err(Error::NotFinished)
    );
    assert_eq!(
        dispatcher.reserve_check(11, 12).unwrap_err(),
        ReserveError::SlotsFull
    );
    dispatcher.request_stop();
    let done = request(&mut check, Operation::Result, &Target::Worker(40));
    check
        .receive(&done, Reply::Report(40, WorkerState::Cancelled(Some(0))))
        .unwrap();
    dispatcher
        .finish_check(&mut check, |r| r.disposition == Disposition::Cancelled)
        .unwrap();
    assert_eq!(dispatcher.exit_outcome(), Some(Outcome::Failed));
}

#[test]
fn accepted_cancel_followed_by_launch_failure_can_commit_and_release_slot() {
    let mut dispatcher = supervisor();
    let mut check = dispatcher.reserve_check(10, 11).unwrap();
    let first = start(&mut check);
    check
        .receive(&first, Reply::Report(5, WorkerState::Running))
        .unwrap();
    check.request_cancel();
    let cancel = request(&mut check, Operation::Cancel, &Target::Worker(5));
    check.receive(&cancel, Reply::CancelAck(5, true)).unwrap();
    let pending = request(&mut check, Operation::Result, &Target::Worker(5));
    check
        .receive(&pending, Reply::Report(5, WorkerState::Cancelled(None)))
        .unwrap();
    let final_result = request(&mut check, Operation::Result, &Target::Worker(5));
    // An ordinary completed or failed exit still contradicts accepted cancellation.
    assert_eq!(
        check.receive(&final_result, Reply::Report(5, WorkerState::Done)),
        Err(Error::WrongReply)
    );
    assert_eq!(
        check.receive(
            &final_result,
            Reply::Report(5, WorkerState::Failed(NonZeroI32::new(1)))
        ),
        Err(Error::WrongReply)
    );
    assert_eq!(
        check.receive(&final_result, Reply::Report(6, WorkerState::Failed(None))),
        Err(Error::WrongWorker)
    );
    // The pinned Broker can overwrite a pending cancelled state if launch raises.
    check
        .receive(&final_result, Reply::Report(5, WorkerState::Failed(None)))
        .unwrap();
    assert_eq!(dispatcher.in_flight(), 1);
    assert_eq!(
        dispatcher.finish_check(&mut check, |_| false),
        Err(Error::NotCommitted)
    );
    assert_eq!(dispatcher.in_flight(), 1);
    dispatcher
        .finish_check(&mut check, |r| r.disposition == Disposition::Failed(None))
        .unwrap();
    assert_eq!(dispatcher.in_flight(), 0);
    dispatcher.request_stop();
    assert_eq!(dispatcher.exit_outcome(), Some(Outcome::Failed));
}

#[test]
fn cancel_before_launch_never_contacts_broker() {
    let mut dispatcher = supervisor();
    let mut check = dispatcher.reserve_check(10, 11).unwrap();
    check.request_cancel();
    assert!(check.take_request().is_none());
    dispatcher
        .finish_check(&mut check, |r| {
            r.disposition == Disposition::Cancelled && r.worker_id.is_none()
        })
        .unwrap();
}

#[test]
fn retry_cancel_only_if_status_proves_worker_still_running() {
    let mut dispatcher = supervisor();
    let mut check = dispatcher.reserve_check(10, 11).unwrap();
    let first = start(&mut check);
    check
        .receive(&first, Reply::Report(5, WorkerState::Running))
        .unwrap();
    check.request_cancel();
    let cancel = request(&mut check, Operation::Cancel, &Target::Worker(5));
    check.receive(&cancel, Reply::Uncertain).unwrap();
    let lookup = request(&mut check, Operation::Status, &Target::Worker(5));
    check
        .receive(&lookup, Reply::Report(5, WorkerState::Running))
        .unwrap();
    let cancel = request(&mut check, Operation::Cancel, &Target::Worker(5));
    check.receive(&cancel, Reply::CancelAck(5, false)).unwrap();
    let result = request(&mut check, Operation::Result, &Target::Worker(5));
    check
        .receive(&result, Reply::Report(5, WorkerState::Done))
        .unwrap();
    dispatcher
        .finish_check(&mut check, |r| r.disposition == Disposition::Passed)
        .unwrap();
}

#[test]
fn temporary_pressure_defers_but_impossible_denied_and_launch_fail() {
    for refusal in [
        Refusal::Admission,
        Refusal::Impossible,
        Refusal::Denied,
        Refusal::Launch,
    ] {
        let mut dispatcher = supervisor();
        let mut check = dispatcher.reserve_check(10, 11).unwrap();
        let ticket = start(&mut check);
        check
            .receive(&ticket, Reply::StartRefused(refusal))
            .unwrap();
        let (expected, aggregate) = if refusal == Refusal::Admission {
            (Disposition::Deferred, Outcome::Clean)
        } else {
            (Disposition::Refused(refusal), Outcome::Failed)
        };
        dispatcher
            .finish_check(&mut check, |r| {
                r.disposition == expected && r.worker_id.is_none()
            })
            .unwrap();
        dispatcher.request_stop();
        assert_eq!(dispatcher.exit_outcome(), Some(aggregate));
    }
}

#[test]
fn reused_run_and_foreign_supervisors_never_accept_old_completions() {
    let mut dispatcher = supervisor();
    let mut other = supervisor();
    let mut original = dispatcher.reserve_check(10, 11).unwrap();
    let first = start(&mut original);
    original
        .receive(&first, Reply::Report(5, WorkerState::Done))
        .unwrap();
    dispatcher.finish_check(&mut original, |_| true).unwrap();
    let mut retry = dispatcher.reserve_check(10, 12).unwrap();
    let mut foreign = other.reserve_check(10, 12).unwrap();
    let second = retry.take_request().unwrap();
    let wrong = foreign.take_request().unwrap();
    assert_ne!(first.target(), second.target());
    for stale in [first, wrong] {
        assert_eq!(
            retry.receive(&stale, Reply::Report(5, WorkerState::Done)),
            Err(Error::Stale)
        );
    }
    retry
        .receive(&second, Reply::Report(6, WorkerState::Done))
        .unwrap();
    assert_eq!(
        other.finish_check(&mut retry, |_| panic!()),
        Err(Error::Stale)
    );
    dispatcher
        .finish_check(&mut retry, |r| r.attempt_id == 12 && r.worker_id == Some(6))
        .unwrap();
    assert_eq!(other.in_flight(), 1);
}

#[test]
fn lost_contact_never_reports_a_clean_drain() {
    let mut dispatcher = supervisor();
    let mut check = dispatcher.reserve_check(10, 11).unwrap();
    dispatcher.request_stop();
    let first = start(&mut check);
    check.receive(&first, Reply::Uncertain).unwrap();
    for _ in 0..5 {
        let status = request(&mut check, Operation::Status, &key());
        check.receive(&status, Reply::Uncertain).unwrap();
    }
    drop(check);
    assert_eq!(dispatcher.phase(), Phase::Draining);
    assert_eq!(dispatcher.exit_outcome(), None);
}
