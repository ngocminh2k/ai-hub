//! When each process of the hub starts, starts again and stops (design.md section 4). No threads, no clock and no
//! processes in here: `run.rs` says what happened, asks what to do now, and does it.

use std::time::{Duration, Instant};

use crate::config::Process;

pub const BAD_CONFIG: i32 = 78; // not started again
pub const ROLE_CHANGED: i32 = 79; // stop everything, ask for the role again

const STEADY: Duration = Duration::from_secs(60); // ran this long: the next wait is the first one again
const PATIENCE: Duration = Duration::from_secs(15); // not ready for this long: tell the user
const HUB_PATIENCE: Duration = Duration::from_secs(30); // the same for a lost connection to the hub
const GRACE: Duration = Duration::from_secs(2); // a child uses all of stop_seconds, then still has to exit
pub const HUB_LOST: &str = "hub_disconnected";

/// The wait before try number `crashes` (from 1).
pub fn wait(crashes: usize) -> Duration {
    Duration::from_secs([2, 4, 8, 16, 32, 60][crashes.clamp(1, 6) - 1])
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Action {
    Start(usize),
    Ask(usize),
    Kill(usize),
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Then {
    Restart,
    Quit,
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Phase {
    Waiting, // for what it comes after
    Starting,
    Up,
    Backoff(Instant),
    Stopping(Option<Instant>), // the time it is ended by force; None: that has been done
    Ended,
    Failed,
}

struct Proc {
    id: String,
    after: Vec<String>,
    ask: bool,
    stop_after: Duration,
    phase: Phase,
    crashes: usize,
    misses: u32, // tries in a row that never got ready
    up_since: Option<Instant>,
    trouble: Option<Instant>, // not ready since
    reason: Option<String>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Health {
    Good,
    Settling, // not all ready, but not for long
    Bad,
    Dead, // nothing runs and nothing will by itself
}

pub struct Hub {
    procs: Vec<Proc>,
    pub stopping: Option<Then>,
}

impl Hub {
    /// Nothing starts before `not_before`.
    pub fn new(list: &[Process], now: Instant, not_before: Instant) -> Self {
        let here = |id: &String| list.iter().any(|p| p.id == *id);
        let procs = list
            .iter()
            .map(|p| Proc {
                id: p.id.clone(),
                after: p.after.iter().filter(|a| here(a)).cloned().collect(),
                ask: p.stop == "line",
                stop_after: Duration::from_secs(p.stop_seconds) + GRACE,
                phase: if not_before > now { Phase::Backoff(not_before) } else { Phase::Waiting },
                crashes: 0,
                misses: 0,
                up_since: None,
                trouble: Some(now),
                reason: None,
            })
            .collect();
        Self { procs, stopping: None }
    }

    /// What to do now. Call after every event and at `wake`.
    pub fn poll(&mut self, now: Instant) -> Vec<Action> {
        let mut todo = Vec::new();
        for i in 0..self.procs.len() {
            if matches!(self.procs[i].phase, Phase::Backoff(until) if now >= until) {
                self.procs[i].phase = Phase::Waiting;
            }
            let (phase, ask) = (self.procs[i].phase, self.procs[i].ask);
            let next = match phase {
                Phase::Waiting if self.clear_to_start(i) => Some((Phase::Starting, Action::Start(i))),
                Phase::Starting | Phase::Up if self.stopping.is_some() && self.clear_to_stop(i) => Some(match ask {
                    true => (Phase::Stopping(Some(now + self.procs[i].stop_after)), Action::Ask(i)),
                    false => (Phase::Stopping(None), Action::Kill(i)),
                }),
                Phase::Stopping(Some(until)) if now >= until => Some((Phase::Stopping(None), Action::Kill(i))),
                _ => None,
            };
            if let Some((phase, action)) = next {
                self.procs[i].phase = phase;
                todo.push(action);
            }
        }
        todo
    }

    fn clear_to_start(&self, i: usize) -> bool {
        self.procs[i].after.iter().all(|a| self.procs.iter().any(|p| p.id == *a && p.phase == Phase::Up))
    }

    /// Everything that came after it has ended.
    fn clear_to_stop(&self, i: usize) -> bool {
        self.procs.iter().all(|p| p.phase == Phase::Ended || !p.after.contains(&self.procs[i].id))
    }

    pub fn ready(&mut self, i: usize, now: Instant) {
        let p = &mut self.procs[i];
        if matches!(p.phase, Phase::Starting | Phase::Up) {
            p.phase = Phase::Up;
            p.up_since.get_or_insert(now);
            (p.misses, p.trouble, p.reason) = (0, None, None);
        }
    }

    pub fn degraded(&mut self, i: usize, reason: Option<String>, now: Instant) {
        let p = &mut self.procs[i];
        p.trouble.get_or_insert(now);
        p.reason = reason;
    }

    pub fn exited(&mut self, i: usize, code: i32, now: Instant) {
        let stopping = self.stopping.is_some();
        let p = &mut self.procs[i];
        let up_since = p.up_since.take();
        p.trouble.get_or_insert(now);
        if stopping {
            p.phase = Phase::Ended;
        } else if code == BAD_CONFIG {
            p.phase = Phase::Failed; // the reason it gave stays
        } else if code == ROLE_CHANGED {
            p.phase = Phase::Ended;
            self.stop(Then::Restart);
        } else {
            p.crashes = if up_since.is_some_and(|t| now - t >= STEADY) { 1 } else { p.crashes + 1 };
            p.misses += u32::from(up_since.is_none());
            p.reason = None;
            p.phase = Phase::Backoff(now + wait(p.crashes));
        }
    }

    pub fn stop(&mut self, then: Then) {
        if self.stopping != Some(Then::Quit) {
            self.stopping = Some(then);
        }
        for p in &mut self.procs {
            if matches!(p.phase, Phase::Waiting | Phase::Backoff(_) | Phase::Failed) {
                p.phase = Phase::Ended;
            }
        }
    }

    /// What comes next, once everything has ended.
    pub fn stopped(&self) -> Option<Then> {
        self.stopping.filter(|_| self.procs.iter().all(|p| p.phase == Phase::Ended))
    }

    /// When something changes by itself; None: only an event can change anything.
    pub fn wake(&self, now: Instant) -> Option<Instant> {
        let timers = self.procs.iter().filter_map(|p| match p.phase {
            Phase::Backoff(until) | Phase::Stopping(Some(until)) => Some(until),
            _ => None,
        });
        let alarms = self.procs.iter().filter_map(Proc::alarm).filter(|t| *t > now);
        timers.chain(alarms).min()
    }

    pub fn is_up(&self, id: &str) -> bool {
        self.procs.iter().any(|p| p.id == id && p.phase == Phase::Up)
    }

    /// Ready, and nothing wrong since.
    pub fn is_ready(&self, i: usize) -> bool {
        self.procs[i].phase == Phase::Up && self.procs[i].trouble.is_none()
    }

    pub fn has_failed(&self) -> bool {
        self.procs.iter().any(|p| p.phase == Phase::Failed)
    }

    /// The processes the user should know about, by index, with the reason each one gave.
    pub fn bad(&self, now: Instant) -> Vec<(usize, Option<&str>)> {
        (0..self.procs.len())
            .filter(|&i| {
                let p = &self.procs[i];
                let held_up = p.phase == Phase::Waiting && !self.clear_to_start(i); // the other one is the news
                !held_up && (p.phase == Phase::Failed || p.misses >= 3 || p.alarm().is_some_and(|t| now >= t))
            })
            .map(|i| (i, self.procs[i].reason.as_deref()))
            .collect()
    }

    /// The ids that are not ready.
    pub fn unready(&self) -> Vec<&str> {
        self.procs.iter().filter(|p| p.trouble.is_some()).map(|p| p.id.as_str()).collect()
    }

    pub fn health(&self, now: Instant) -> Health {
        let idle = |p: &Proc| matches!(p.phase, Phase::Failed | Phase::Waiting | Phase::Ended);
        if self.has_failed() && self.procs.iter().all(idle) {
            Health::Dead
        } else if !self.bad(now).is_empty() {
            Health::Bad
        } else if self.unready().is_empty() {
            Health::Good
        } else {
            Health::Settling
        }
    }
}

impl Proc {
    fn alarm(&self) -> Option<Instant> {
        let lost = self.phase == Phase::Up && self.reason.as_deref() == Some(HUB_LOST);
        Some(self.trouble? + if lost { HUB_PATIENCE } else { PATIENCE })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use Action::*;

    fn list() -> Vec<Process> {
        crate::config::Shipped::load(None).unwrap().processes
    }

    fn secs(n: u64) -> Duration {
        Duration::from_secs(n)
    }

    /// nats 0, registry 1, router 2, worker 3: all started and ready.
    fn running(t: Instant) -> Hub {
        let mut hub = Hub::new(&list(), t, t);
        assert_eq!(hub.poll(t), [Start(0)]);
        hub.ready(0, t);
        assert_eq!(hub.poll(t), [Start(1), Start(2), Start(3)]);
        (1..4).for_each(|i| hub.ready(i, t));
        assert_eq!((hub.poll(t), hub.wake(t), hub.health(t)), (vec![], None, Health::Good));
        hub
    }

    #[test]
    fn starts_in_order_and_a_member_does_not_wait_for_nats() {
        let t = Instant::now();
        running(t);
        let worker: Vec<_> = list().into_iter().filter(|p| p.id == "worker").collect();
        assert_eq!(Hub::new(&worker, t, t).poll(t), [Start(0)]);
    }

    #[test]
    fn waits_longer_after_each_crash_and_forgets_after_a_steady_minute() {
        let mut t = Instant::now();
        let mut hub = running(t);
        for expected in [2, 4, 8, 16, 32, 60, 60] {
            hub.exited(2, 1, t);
            assert_eq!(hub.poll(t + secs(expected) - Duration::from_millis(1)), []);
            assert!(hub.wake(t).unwrap() <= t + secs(expected));
            t += secs(expected);
            assert_eq!(hub.poll(t), [Start(2)]);
        }
        hub.ready(2, t);
        hub.exited(2, 1, t + secs(59)); // not steady yet
        assert_eq!(hub.poll(t + secs(59 + 59)), []);
        t += secs(59 + 60);
        assert_eq!(hub.poll(t), [Start(2)]);
        hub.ready(2, t);
        t += secs(60);
        hub.exited(2, 0, t); // an exit nobody asked for, whatever the code
        assert_eq!(hub.poll(t + secs(2)), [Start(2)]);
    }

    #[test]
    fn three_tries_that_never_get_ready_need_attention() {
        let mut t = Instant::now();
        let mut hub = running(t);
        for (tries, health) in [(1, Health::Settling), (2, Health::Settling), (3, Health::Bad)] {
            hub.exited(2, 1, t);
            // the first exit was of a router that had been ready
            assert_eq!(hub.procs[2].misses, tries - 1);
            t += wait(tries as usize);
            assert_eq!(hub.poll(t), [Start(2)]);
            if tries == 3 {
                hub.exited(2, 1, t); // the third miss
                assert_eq!(hub.bad(t), [(2, None)]);
            }
            assert_eq!(hub.health(t), health);
        }
        t += wait(4);
        assert_eq!(hub.poll(t), [Start(2)]); // it goes on trying
        hub.ready(2, t);
        assert_eq!(hub.health(t), Health::Good);
    }

    #[test]
    fn slow_starts_and_a_lost_hub_need_attention_in_time() {
        let t = Instant::now();
        let mut hub = running(t);
        hub.degraded(3, Some("other".into()), t);
        assert_eq!((hub.health(t + secs(14)), hub.health(t + secs(15))), (Health::Settling, Health::Bad));
        hub.ready(3, t);
        hub.degraded(3, Some(HUB_LOST.into()), t);
        assert_eq!(hub.wake(t), Some(t + secs(30)));
        assert_eq!((hub.health(t + secs(29)), hub.health(t + secs(30))), (Health::Settling, Health::Bad));
        // nats never gets ready: only nats is named, not the three that wait for it
        let mut hub = Hub::new(&list(), t, t);
        hub.poll(t);
        assert_eq!(hub.bad(t + secs(15)), [(0, None)]);
    }

    #[test]
    fn code_78_is_final_and_keeps_its_reason() {
        let t = Instant::now();
        let mut hub = running(t);
        hub.degraded(2, Some("port_in_use".into()), t);
        hub.exited(2, BAD_CONFIG, t);
        assert_eq!(hub.poll(t + secs(3600)), []);
        assert_eq!(hub.bad(t), [(2, Some("port_in_use"))]);
        assert_eq!(hub.health(t), Health::Bad);
        (0..4).filter(|i| *i != 2).for_each(|i| hub.exited(i, BAD_CONFIG, t));
        assert_eq!(hub.health(t), Health::Dead);
    }

    #[test]
    fn code_79_stops_everything_nats_last_then_restarts() {
        let t = Instant::now();
        let mut hub = running(t);
        hub.exited(1, ROLE_CHANGED, t);
        assert_eq!(hub.poll(t), [Ask(2), Ask(3)]);
        hub.exited(2, 0, t);
        assert_eq!((hub.poll(t), hub.stopped()), (vec![], None));
        hub.exited(3, ROLE_CHANGED, t);
        assert_eq!(hub.poll(t), [Kill(0)]);
        hub.exited(0, 1, t);
        assert_eq!(hub.stopped(), Some(Then::Restart));
    }

    #[test]
    fn stops_nats_last_and_ends_by_force_what_does_not_listen() {
        let t = Instant::now();
        let mut hub = running(t);
        hub.exited(3, 1, t); // between two tries: must not start again
        hub.stop(Then::Restart);
        hub.stop(Then::Quit);
        hub.stop(Then::Restart); // quitting wins
        assert_eq!(hub.poll(t), [Ask(1), Ask(2)]);
        hub.exited(1, 0, t);
        assert_eq!(hub.wake(t), Some(t + secs(12)));
        assert_eq!(hub.poll(t + secs(11)), []);
        assert_eq!(hub.poll(t + secs(12)), [Kill(2)]);
        assert_eq!(hub.poll(t + secs(12)), []);
        hub.exited(2, 1, t + secs(12));
        assert_eq!(hub.poll(t + secs(12)), [Kill(0)]);
        hub.exited(0, 1, t + secs(12));
        assert_eq!(hub.stopped(), Some(Then::Quit));
    }

    #[test]
    fn a_delayed_start_waits() {
        let t = Instant::now();
        let mut hub = Hub::new(&list(), t, t + secs(4));
        assert_eq!((hub.poll(t), hub.poll(t + secs(4))), (vec![], vec![Start(0)]));
    }
}
