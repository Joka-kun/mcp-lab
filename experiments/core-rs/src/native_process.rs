//! Bounded capture for the fixed experimental adapter. Not a tool accepting commands.
use std::{
    io,
    os::{
        fd::{AsFd, BorrowedFd},
        unix::process::{CommandExt, ExitStatusExt},
    },
    process::{Child, Command, ExitStatus, Stdio},
    sync::Mutex,
    thread,
    time::{Duration, Instant},
};

use rustix::{
    event::{PollFd, PollFlags, Timespec, poll},
    fs::{OFlags, fcntl_getfl, fcntl_setfl},
    io::{Errno, FdFlags, fcntl_setfd, read},
    process::{
        Pid, PidfdFlags, Signal, WaitId, WaitIdOptions, WaitOptions, kill_process_group,
        pidfd_open, test_kill_process_group, waitid, waitpgid,
    },
};
use serde::Serialize;

const POLL: Duration = Duration::from_millis(20);
const STOP_GRACE: Duration = Duration::from_secs(1);
const STOP_DRAIN: Duration = Duration::from_secs(5);
static SPAWN: Mutex<()> = Mutex::new(());

#[derive(Debug, PartialEq, Eq)]
pub(super) enum ProcessError {
    Start,
    Timeout,
    OutputLimit,
    Io,
    Utf8,
}

#[derive(Serialize)]
pub(super) struct Output {
    pub(super) returncode: i32,
    pub(super) stdout: String,
    pub(super) stderr: String,
}

pub(super) struct RawOutput {
    pub(super) returncode: i32,
    pub(super) stdout: Vec<u8>,
    pub(super) stderr: Vec<u8>,
}

impl RawOutput {
    fn into_text(self, strict_stdout: bool) -> Result<Output, ProcessError> {
        let stdout = if strict_stdout {
            String::from_utf8(self.stdout).map_err(|_| ProcessError::Utf8)?
        } else {
            crate::decode_lossy_owned(self.stdout)
        };
        Ok(Output {
            returncode: self.returncode,
            stdout,
            stderr: crate::decode_lossy_owned(self.stderr),
        })
    }
}

// A process-wide spawn lock keeps transiently inheritable descriptors from
// crossing into another adapter's child. Drop restores CLOEXEC after spawn.
struct Inherit<'a>(BorrowedFd<'a>);

impl Drop for Inherit<'_> {
    fn drop(&mut self) {
        let _ = fcntl_setfd(self.0, FdFlags::CLOEXEC);
    }
}

fn spawn(
    stdin: Stdio,
    command: &mut Command,
    pass: &[BorrowedFd<'_>],
) -> Result<Child, ProcessError> {
    command
        .process_group(0)
        .stdin(stdin)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let _launch = SPAWN.lock().map_err(|_| ProcessError::Start)?;
    let mut guards = Vec::new();
    for fd in pass {
        fcntl_setfd(*fd, FdFlags::empty()).map_err(|_| ProcessError::Start)?;
        guards.push(Inherit(*fd));
    }
    command.spawn().map_err(|_| ProcessError::Start)
}

struct Group {
    child: Child,
    id: Pid,
    stopped: bool,
}

impl Group {
    fn leader_exited(&self) -> Result<bool, ProcessError> {
        // Keep the leader waitable until the first group signal, so its PID
        // cannot be reused between observing exit and beginning cleanup.
        match waitid(
            WaitId::Pid(self.id),
            WaitIdOptions::EXITED | WaitIdOptions::NOHANG | WaitIdOptions::NOWAIT,
        ) {
            Ok(status) => Ok(status.is_some()),
            Err(Errno::INTR) => Ok(false),
            Err(_) => Err(ProcessError::Io),
        }
    }

    fn reap_adopted(&self) {
        while let Ok(Some(_)) = waitpgid(self.id, WaitOptions::NOHANG) {}
    }

    fn stop(&mut self) -> io::Result<ExitStatus> {
        let _ = kill_process_group(self.id, Signal::TERM);
        let deadline = Instant::now() + STOP_GRACE;
        while test_kill_process_group(self.id).is_ok() {
            if self.child.try_wait()?.is_some() {
                self.reap_adopted();
            }
            if test_kill_process_group(self.id).is_err() {
                break;
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                let _ = kill_process_group(self.id, Signal::KILL);
                break;
            }
            thread::sleep(POLL.min(left));
        }
        let status = self.child.wait()?;
        let deadline = Instant::now() + STOP_GRACE;
        loop {
            self.reap_adopted();
            let left = deadline.saturating_duration_since(Instant::now());
            if test_kill_process_group(self.id).is_err() || left.is_zero() {
                break;
            }
            thread::sleep(POLL.min(left));
        }
        self.stopped = true;
        Ok(status)
    }
}

impl Drop for Group {
    fn drop(&mut self) {
        if !self.stopped {
            let _ = self.stop();
        }
    }
}

pub(super) fn bounded(
    command: &mut Command,
    pass: &[BorrowedFd<'_>],
    timeout: Duration,
    max_bytes: usize,
) -> Result<Output, ProcessError> {
    bounded_bytes(command, pass, timeout, max_bytes)?.into_text(false)
}

pub(super) fn bounded_utf8(
    command: &mut Command,
    pass: &[BorrowedFd<'_>],
    timeout: Duration,
    max_bytes: usize,
) -> Result<Output, ProcessError> {
    bounded_bytes(command, pass, timeout, max_bytes)?.into_text(true)
}

fn poll_timeout(left: Duration, event_driven: bool) -> Timespec {
    let duration = if event_driven { left } else { POLL.min(left) };
    Timespec {
        tv_sec: duration.as_secs().min(i64::MAX as u64) as i64,
        tv_nsec: duration.subsec_nanos().into(),
    }
}

// Preserve geometric growth for ordinary reads, but don't reserve more than
// the shared capture budget. Reclaim spare capacity from the other stream
// only when its reservation would prevent this stream from growing.
fn append_capture(output: &mut [Vec<u8>; 2], lane: usize, bytes: &[u8], limit: usize) {
    let [stdout, stderr] = output;
    let (current, other) = if lane == 0 {
        (stdout, stderr)
    } else {
        (stderr, stdout)
    };
    let required = current.len() + bytes.len();
    if required > current.capacity() {
        if required > limit.saturating_sub(other.capacity()) {
            other.shrink_to_fit();
        }
        let target = required
            .max(current.capacity().saturating_mul(2))
            .min(limit.saturating_sub(other.capacity()))
            .max(required);
        current.reserve_exact(target - current.len());
    }
    current.extend_from_slice(bytes);
}

pub(super) fn bounded_bytes(
    command: &mut Command,
    pass: &[BorrowedFd<'_>],
    timeout: Duration,
    max_bytes: usize,
) -> Result<RawOutput, ProcessError> {
    bounded_input(command, pass, timeout, max_bytes, Stdio::null())
}
pub(super) fn bounded_input(
    command: &mut Command,
    pass: &[BorrowedFd<'_>],
    timeout: Duration,
    max_bytes: usize,
    stdin: Stdio,
) -> Result<RawOutput, ProcessError> {
    let child = spawn(stdin, command, pass)?;
    let id = i32::try_from(child.id())
        .ok()
        .and_then(Pid::from_raw)
        .ok_or(ProcessError::Start)?;
    let mut group = Group {
        child,
        id,
        stopped: false,
    };
    // A pidfd wakes poll on leader exit even when descendants hold both pipes.
    // Older kernels or restricted sandboxes retain the bounded waitid polling path.
    let pidfd = pidfd_open(id, PidfdFlags::empty()).ok();
    let stdout = group.child.stdout.take().ok_or(ProcessError::Io)?;
    let stderr = group.child.stderr.take().ok_or(ProcessError::Io)?;
    let streams = [stdout.as_fd(), stderr.as_fd()];
    let mut lanes = [0, 1];
    let mut active = streams.len();
    let mut fds = [
        PollFd::from_borrowed_fd(streams[0], PollFlags::IN),
        PollFd::from_borrowed_fd(streams[1], PollFlags::IN),
        PollFd::from_borrowed_fd(
            pidfd.as_ref().map_or(streams[0], AsFd::as_fd),
            PollFlags::IN,
        ),
    ];
    for fd in streams {
        let flags = fcntl_getfl(fd).map_err(|_| ProcessError::Io)?;
        fcntl_setfl(fd, flags | OFlags::NONBLOCK).map_err(|_| ProcessError::Io)?;
    }

    let mut exit = None;
    let mut deadline = Instant::now() + timeout;
    let mut output = [Vec::new(), Vec::new()];
    let mut remaining = max_bytes;
    let mut buffer = [0; 65536];
    loop {
        if exit.is_none() && group.leader_exited()? {
            exit = Some(group.stop().map_err(|_| ProcessError::Io)?);
            deadline = Instant::now() + STOP_DRAIN;
        }
        if active == 0
            && let Some(status) = exit
        {
            let [stdout, stderr] = output;
            return Ok(RawOutput {
                returncode: status
                    .code()
                    .unwrap_or_else(|| -status.signal().unwrap_or(1)),
                stdout,
                stderr,
            });
        }
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(ProcessError::Timeout);
        }
        let watch_exit = exit.is_none() && pidfd.is_some();
        let slice = poll_timeout(left, watch_exit || exit.is_some());
        // Keep the process descriptor outside the mutable pipe lanes. Temporarily
        // move it into the active prefix for poll, then restore it before reading.
        let count = active + usize::from(watch_exit);
        if watch_exit {
            fds.swap(active, 2);
        }
        let ready = poll(&mut fds[..count], Some(&slice));
        if watch_exit {
            fds.swap(active, 2);
        }
        match ready {
            Ok(0) | Err(Errno::INTR) => continue,
            Ok(_) => (),
            Err(_) => return Err(ProcessError::Io),
        }
        // Check the budget on each pipe so neither stream can separately use it all.
        for index in (0..active).rev() {
            if fds[index].revents().is_empty() {
                continue;
            }
            let lane = lanes[index];
            let length = buffer.len().min(remaining.saturating_add(1));
            match read(streams[lane], &mut buffer[..length]) {
                Ok(0) => {
                    active -= 1;
                    fds.swap(index, active);
                    lanes.swap(index, active);
                }
                Ok(n) if n > remaining => return Err(ProcessError::OutputLimit),
                Ok(n) => {
                    remaining -= n;
                    append_capture(&mut output, lane, &buffer[..n], max_bytes);
                }
                Err(Errno::AGAIN | Errno::INTR) => (),
                Err(_) => return Err(ProcessError::Io),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn python(script: &str) -> Command {
        let mut command = Command::new("/usr/bin/python3");
        command.env_clear().args(["-I", "-B", "-S", "-c", script]);
        command
    }

    #[test]
    fn event_driven_wait_uses_deadline_and_fallback_stays_bounded() {
        let left = Duration::from_millis(2345);
        let event = poll_timeout(left, true);
        assert_eq!((event.tv_sec, event.tv_nsec), (2, 345_000_000));
        let fallback = poll_timeout(left, false);
        assert_eq!((fallback.tv_sec, fallback.tv_nsec), (0, 20_000_000));
        let short = poll_timeout(Duration::from_millis(3), false);
        assert_eq!((short.tv_sec, short.tv_nsec), (0, 3_000_000));
    }

    #[test]
    fn output_decoding_reuses_valid_buffer_and_preserves_lossy_bytes() {
        let bytes = "stdout: Я🙂".as_bytes().to_vec();
        let allocation = bytes.as_ptr();
        let decoded = crate::decode_lossy_owned(bytes);
        assert_eq!(decoded, "stdout: Я🙂");
        assert_eq!(decoded.as_ptr(), allocation);
        for bytes in [
            vec![],
            vec![0xff, b'a', 0xe2, 0x82],
            vec![0xf0, 0x28, 0x8c, 0xbc],
        ] {
            let expected = String::from_utf8_lossy(&bytes).into_owned();
            assert_eq!(crate::decode_lossy_owned(bytes), expected);
        }
    }

    #[test]
    fn capture_reclaims_only_spare_capacity_and_keeps_both_streams() {
        let mut output = [Vec::new(), Vec::new()];
        append_capture(&mut output, 0, &[1; 16], 100);
        append_capture(&mut output, 0, &[2; 17], 100);
        append_capture(&mut output, 0, &[3; 1], 100);
        assert!(output[0].capacity() > output[0].len());
        append_capture(&mut output, 1, &[4; 66], 100);
        assert_eq!(output[0].len(), 34);
        assert_eq!(output[0][..16], [1; 16]);
        assert_eq!(output[0][16..33], [2; 17]);
        assert_eq!(output[0][33], 3);
        assert_eq!(output[1], vec![4; 66]);
        assert!(output[0].capacity() + output[1].capacity() <= 100);
    }

    #[test]
    fn irregular_capture_keeps_allocation_within_shared_budget() {
        let cap = 100_003;
        for (stdout, stderr) in [(100_003, 0), (0, 100_003), (63_000, 37_003)] {
            let script = format!("import os; os.write(1,b'a'*{stdout}); os.write(2,b'b'*{stderr})");
            let output =
                bounded_bytes(&mut python(&script), &[], Duration::from_secs(3), cap).unwrap();
            assert_eq!(output.stdout, vec![b'a'; stdout]);
            assert_eq!(output.stderr, vec![b'b'; stderr]);
            assert!(
                output.stdout.capacity() + output.stderr.capacity() <= cap,
                "allocated {} + {} for a {cap}-byte capture",
                output.stdout.capacity(),
                output.stderr.capacity()
            );
        }
    }

    #[test]
    fn keeps_both_streams_and_the_native_exit_code_under_one_cap() {
        let script = "import os; os.write(1,b'123'); os.write(2,b'456'); os._exit(3)";
        let output = bounded(&mut python(script), &[], Duration::from_secs(3), 6).unwrap();
        assert_eq!(
            (
                output.returncode,
                output.stdout.as_str(),
                output.stderr.as_str()
            ),
            (3, "123", "456")
        );
        assert!(matches!(
            bounded(&mut python(script), &[], Duration::from_secs(3), 5),
            Err(ProcessError::OutputLimit)
        ));
    }

    #[test]
    fn strict_stdout_refuses_bad_bytes_without_changing_lossy_callers() {
        let script = "import os; os.write(1,b'\\xff'); os.write(2,b'\\xff')";
        let lossy = bounded(&mut python(script), &[], Duration::from_secs(3), 2).unwrap();
        assert_eq!((lossy.stdout.as_str(), lossy.stderr.as_str()), ("�", "�"));
        assert!(matches!(
            bounded_utf8(&mut python(script), &[], Duration::from_secs(3), 2),
            Err(ProcessError::Utf8)
        ));
    }

    #[test]
    fn keeps_remaining_stream_after_either_pipe_closes() {
        for (closed, open) in [(1, 2), (2, 1)] {
            let script = format!(
                "import os; os.close({closed}); data = b'x' * 131072; \nwhile data: data = data[os.write({open}, data):]"
            );
            let output = bounded_bytes(&mut python(&script), &[], Duration::from_secs(3), 131072)
                .unwrap_or_else(|error| panic!("{error:?}"));
            assert_eq!(output.returncode, 0);
            let (empty, filled) = if closed == 1 {
                (output.stdout, output.stderr)
            } else {
                (output.stderr, output.stdout)
            };
            assert!(empty.is_empty());
            assert_eq!(filled, vec![b'x'; 131072]);
        }
    }

    #[test]
    fn closing_either_pipe_early_preserves_the_other_lane_and_budget() {
        for (closed, open) in [(1, 2), (2, 1)] {
            let script = format!(
                "import os,time; os.write({closed},b'early'); os.close({closed}); time.sleep(.05); os.write({open},b'late')"
            );
            let output = bounded(&mut python(&script), &[], Duration::from_secs(3), 9).unwrap();
            let expected = if closed == 1 {
                ("early", "late")
            } else {
                ("late", "early")
            };
            assert_eq!((output.stdout.as_str(), output.stderr.as_str()), expected);
            assert_eq!(output.returncode, 0);
            assert!(matches!(
                bounded(&mut python(&script), &[], Duration::from_secs(3), 8),
                Err(ProcessError::OutputLimit)
            ));
        }
    }

    #[test]
    fn deadline_is_enforced_even_after_both_pipes_close() {
        let start = Instant::now();
        let mut command = python("import os,time; os.close(1); os.close(2); time.sleep(20)");
        assert!(matches!(
            bounded(&mut command, &[], Duration::from_millis(150), 32),
            Err(ProcessError::Timeout)
        ));
        assert!(start.elapsed() < Duration::from_secs(8));
    }

    #[test]
    fn kill_escalation_closes_pipes_from_a_term_ignoring_descendant() {
        let start = Instant::now();
        let mut command = python(
            "import os,signal,time; child=os.fork(); (signal.signal(signal.SIGTERM, signal.SIG_IGN), time.sleep(20), os._exit(0)) if child == 0 else (os.write(1,b'done'), os._exit(0))",
        );
        let output = bounded(&mut command, &[], Duration::from_secs(4), 32).unwrap();
        assert_eq!((output.returncode, output.stdout.as_str()), (0, "done"));
        assert!(start.elapsed() < Duration::from_secs(4));
    }

    #[test]
    fn exited_leader_does_not_leave_an_inherited_pipe_open() {
        let start = Instant::now();
        let mut command = python(
            "import os,time; child=os.fork(); (time.sleep(20) if child == 0 else os.write(1,b'done')); os._exit(0)",
        );
        let output = bounded(&mut command, &[], Duration::from_secs(4), 32).unwrap();
        assert_eq!((output.returncode, output.stdout.as_str()), (0, "done"));
        assert!(start.elapsed() < Duration::from_secs(4));
    }
}
