use alloc::sync::{Arc, Weak};
use core::sync::atomic::{AtomicBool, Ordering};

use axpoll::IoEvents;
use axpoll_set::PollSet;
use linux_raw_sys::general::{ONLCR, OPOST};
use ringbuf::{
    Cons, HeapRb, Prod,
    traits::{Consumer, Observer, Producer},
};

use super::{
    PtsInstance, Tty,
    terminal::{
        Terminal,
        ldisc::{ProcessMode, TtyConfig, TtyRead, TtyWrite},
        termios::Termios2,
    },
};
use crate::sync::RawSpinLock;

const PTY_BUF_SIZE: usize = 4096;

pub type PtyDriver = Tty<PtyReader, PtyWriter>;

type Buffer = Arc<HeapRb<u8>>;

type SharedConsumer = Arc<RawSpinLock<Cons<Buffer>>>;

/// What the devpts instance must do once one end of a pty has closed.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum SlotAction {
    Keep,
    /// The master is gone: Linux devpts_pty_kill() drops the node while a slave
    /// that is still open keeps the index.
    Hide,
    /// Neither end can be reached any more, so the index goes back.
    Release,
}

/// How many descriptors each end of one pty has open, and the index they hold.
#[derive(Default)]
struct PtyLinkState {
    master_opens: usize,
    slave_opens: usize,
    master_closed: bool,
    /// The ptmx open that creates this pty has not reached `open()` yet. Linux
    /// installs the master in tty_init_dev() before devpts_pty_new() publishes
    /// the node, so a slave open in that window must not see "master gone".
    master_creating: bool,
    slot: Option<(Weak<PtsInstance>, u32)>,
}

impl PtyLinkState {
    fn creating() -> Self {
        Self {
            master_creating: true,
            ..Self::default()
        }
    }

    /// Linux pty_open() refuses a slave whose master is gone with `EIO`.
    fn open(&mut self, master: bool) -> crate::StarryResult<()> {
        if master {
            self.master_creating = false;
            self.master_opens += 1;
        } else {
            if self.master_closed || (self.master_opens == 0 && !self.master_creating) {
                return Err(crate::StarryError::Io);
            }
            self.slave_opens += 1;
        }
        Ok(())
    }

    /// The ptmx open failed on its way to installing the master, so the index
    /// its creation reserved goes back exactly as a close would return it.
    fn abandon_creation(&mut self) -> SlotAction {
        if !self.master_creating {
            return SlotAction::Keep;
        }
        self.master_creating = false;
        self.master_closed = true;
        if self.slave_opens > 0 {
            SlotAction::Hide
        } else {
            SlotAction::Release
        }
    }

    fn opens(&self, master: bool) -> usize {
        if master {
            self.master_opens
        } else {
            self.slave_opens
        }
    }

    fn close(&mut self, master: bool) -> SlotAction {
        if master {
            self.master_opens = self.master_opens.saturating_sub(1);
            if self.master_opens > 0 {
                return SlotAction::Keep;
            }
            self.master_closed = true;
        } else {
            self.slave_opens = self.slave_opens.saturating_sub(1);
        }
        if !self.master_closed {
            return SlotAction::Keep;
        }
        if self.slave_opens > 0 {
            SlotAction::Hide
        } else {
            SlotAction::Release
        }
    }
}

/// Both ends of one pty account for their opens and closes here, so the index
/// cannot be released while an open of either end is in flight.
pub(crate) struct PtyLink {
    state: RawSpinLock<PtyLinkState>,
    /// Set while an end has no descriptor open; its peer reads that as
    /// EOF/POLLHUP. Only ever written under `state`, together with the count.
    master_closed: Arc<AtomicBool>,
    slave_closed: Arc<AtomicBool>,
}

impl Drop for PtyLink {
    /// Both writers hold the link, and the line discipline holds a copy of one
    /// of them, so this is the first point at which nothing can open the pty
    /// again: a creation whose master never opened gives its index back here.
    fn drop(&mut self) {
        let mut state = self.state.lock_irqsave();
        let action = state.abandon_creation();
        let Some((instance, index)) = state.slot.clone() else {
            return;
        };
        let Some(instance) = instance.upgrade() else {
            return;
        };
        match action {
            SlotAction::Keep => {}
            SlotAction::Hide => instance.hide_slave(index),
            SlotAction::Release => {
                drop(state);
                instance.release_slave(index);
            }
        }
    }
}

impl PtyLink {
    fn new(master_closed: Arc<AtomicBool>, slave_closed: Arc<AtomicBool>) -> Self {
        Self {
            state: RawSpinLock::new(PtyLinkState::creating()),
            master_closed,
            slave_closed,
        }
    }

    fn end_closed(&self, master: bool) -> &AtomicBool {
        if master {
            &self.master_closed
        } else {
            &self.slave_closed
        }
    }

    pub(crate) fn bind(&self, instance: &Arc<PtsInstance>, index: u32) {
        self.state.lock_irqsave().slot = Some((Arc::downgrade(instance), index));
    }

    /// Linux pty_open() clears TTY_OTHER_CLOSED on the peer, so an end that
    /// opens again stops reading as hung up from the other side.
    fn opening(&self, master: bool) -> crate::StarryResult<()> {
        let mut state = self.state.lock_irqsave();
        state.open(master)?;
        self.end_closed(master).store(false, Ordering::Release);
        Ok(())
    }

    fn closing(&self, master: bool) {
        let mut state = self.state.lock_irqsave();
        let action = state.close(master);
        if state.opens(master) == 0 {
            self.end_closed(master).store(true, Ordering::Release);
        }
        drop(state);
        self.settle(action);
    }

    fn settle(&self, action: SlotAction) {
        if matches!(action, SlotAction::Keep) {
            return;
        }
        let mut state = self.state.lock_irqsave();
        let Some((instance, index)) = state.slot.clone() else {
            return;
        };
        let Some(instance) = instance.upgrade() else {
            state.slot = None;
            return;
        };
        match action {
            SlotAction::Keep => {}
            SlotAction::Hide => instance.hide_slave(index),
            SlotAction::Release => {
                state.slot = None;
                drop(state);
                instance.release_slave(index);
            }
        }
    }
}

pub struct PtyReader(SharedConsumer, Arc<AtomicBool>, Arc<PollSet>);

impl PtyReader {
    pub fn new(
        consumer: SharedConsumer,
        writer_closed: Arc<AtomicBool>,
        writer_poll: Arc<PollSet>,
    ) -> Self {
        Self(consumer, writer_closed, writer_poll)
    }
}

impl TtyRead for PtyReader {
    fn read(&mut self, buf: &mut [u8]) -> usize {
        let count = read_pty_buffer(&mut self.0.lock(), buf);
        if count != 0 {
            // Publish the consumed bytes before notifying the writer.
            unsafe { self.2.wake(IoEvents::OUT) };
        }
        count
    }

    fn discard_input(&mut self) -> crate::StarryResult<()> {
        self.0.lock().clear();
        unsafe { self.2.wake(IoEvents::OUT) };
        Ok(())
    }

    fn closed(&self) -> bool {
        self.1.load(Ordering::Acquire)
    }
}

#[derive(Clone)]
pub struct PtyWriter {
    producer: Arc<RawSpinLock<Prod<Buffer>>>,
    consumer: SharedConsumer,
    peer_poll: Arc<PollSet>,
    link: Arc<PtyLink>,
    master: bool,
    local_poll: Arc<PollSet>,
}

impl PtyWriter {
    pub fn new(
        buffer: Buffer,
        consumer: SharedConsumer,
        poll_rx: Arc<PollSet>,
        link: Arc<PtyLink>,
        master: bool,
        poll_tx: Arc<PollSet>,
    ) -> Self {
        Self {
            producer: Arc::new(RawSpinLock::new(Prod::new(buffer))),
            consumer,
            peer_poll: poll_rx,
            link,
            master,
            local_poll: poll_tx,
        }
    }
}

impl TtyWrite for PtyWriter {
    fn opened(&self) -> crate::StarryResult<()> {
        self.link.opening(self.master)?;
        unsafe { self.peer_poll.wake(IoEvents::OUT) };
        Ok(())
    }

    fn closing(&self) {
        self.link.closing(self.master);
    }

    fn write(&self, buf: &[u8]) {
        let read = self.try_write(buf);
        if read < buf.len() {
            warn!("Discarding {} bytes written to pty", buf.len() - read);
        }
    }

    fn try_write(&self, buf: &[u8]) -> usize {
        let read = write_pty_buffer(&mut self.producer.lock(), buf);
        // PTY bytes are committed before waking the peer reader.
        unsafe { self.peer_poll.wake(IoEvents::IN) };
        read
    }

    fn write_output(&self, buf: &[u8], term: Option<&Termios2>) -> crate::StarryResult<usize> {
        if buf.is_empty() {
            return Ok(0);
        }
        let closed = self.link.end_closed(!self.master).load(Ordering::Acquire);
        if closed {
            return Err(crate::StarryError::Io);
        }
        let translate = term.is_some_and(|term| term.has_oflag(OPOST) && term.has_oflag(ONLCR));
        let written = if translate {
            let mut producer = self.producer.lock();
            let mut consumed = 0;
            for piece in buf.split_inclusive(|&byte| byte == b'\n') {
                let Some(prefix) = piece.strip_suffix(b"\n") else {
                    consumed += producer.push_slice(piece);
                    break;
                };
                let count = producer.push_slice(prefix);
                consumed += count;
                if count != prefix.len() || producer.vacant_len() < 2 {
                    break;
                }
                producer.push_slice(b"\r\n");
                consumed += 1;
            }
            drop(producer);
            if consumed != 0 {
                // Publish both bytes of a translated newline before waking.
                unsafe { self.peer_poll.wake(IoEvents::IN) };
            }
            consumed
        } else {
            self.try_write(buf)
        };
        if written == 0 {
            Err(crate::StarryError::WouldBlock)
        } else {
            Ok(written)
        }
    }

    fn output_events(&self) -> IoEvents {
        if self.link.end_closed(!self.master).load(Ordering::Acquire) {
            IoEvents::HUP
        } else if self.producer.lock().vacant_len() != 0 {
            IoEvents::OUT
        } else {
            IoEvents::empty()
        }
    }

    fn output_poll_source(&self) -> Option<&PollSet> {
        Some(&self.local_poll)
    }

    fn discard_output(&self) -> crate::StarryResult<()> {
        {
            let _producer = self.producer.lock();
            self.consumer.lock().clear();
        }
        unsafe { self.local_poll.wake(IoEvents::OUT) };
        Ok(())
    }

    fn close(&self) {
        // `closing()` already published the hangup under the link lock; wake
        // the peer so a blocked poll()/read() observes it once the bytes
        // buffered before the close are drained.
        unsafe {
            self.peer_poll
                .wake_all(IoEvents::IN | IoEvents::OUT | IoEvents::HUP)
        };
    }

    fn update_termios(
        &self,
        old: &Termios2,
        new: &Termios2,
        drain: bool,
        publish: &mut dyn FnMut(),
    ) -> crate::StarryResult<()> {
        if drain {
            self.drain()?;
        }
        self.termios_changed(old, new)?;
        publish();
        if self.master {
            // The master shares `Terminal::termios` with the slave's
            // interrupt-driven line discipline; wake its input pump so a
            // canonical -> non-canonical update flushes any buffered line.
            unsafe { self.peer_poll.wake(IoEvents::IN) };
        }
        Ok(())
    }
}

fn read_pty_buffer(consumer: &mut Cons<Buffer>, buf: &mut [u8]) -> usize {
    consumer.pop_slice(buf)
}

fn write_pty_buffer(producer: &mut Prod<Buffer>, buf: &[u8]) -> usize {
    producer.push_slice(buf)
}

pub(crate) fn create_pty_pair() -> (Arc<PtyDriver>, Arc<PtyDriver>, Arc<PtyLink>) {
    let master_to_slave = Arc::new(HeapRb::new(PTY_BUF_SIZE));
    let slave_to_master = Arc::new(HeapRb::new(PTY_BUF_SIZE));
    let poll_rx_slave = Arc::new(PollSet::new());
    let poll_rx_master = Arc::new(PollSet::new());
    // Each end's hangup flag is set by `PtyLink` when that end's last
    // descriptor closes; the peer reader observes it as POLLHUP / EOF.
    let master_closed = Arc::new(AtomicBool::new(false));
    let slave_closed = Arc::new(AtomicBool::new(false));
    let master_to_slave_consumer = Arc::new(RawSpinLock::new(Cons::new(master_to_slave.clone())));
    let slave_to_master_consumer = Arc::new(RawSpinLock::new(Cons::new(slave_to_master.clone())));

    let terminal = Arc::new(Terminal::default());
    let link = Arc::new(PtyLink::new(master_closed.clone(), slave_closed.clone()));

    let master = Tty::new(
        terminal.clone(),
        super::TtyOrigin::Pty,
        TtyConfig {
            reader: PtyReader::new(
                slave_to_master_consumer.clone(),
                slave_closed.clone(),
                poll_rx_slave.clone(),
            ),
            writer: PtyWriter::new(
                master_to_slave.clone(),
                master_to_slave_consumer.clone(),
                poll_rx_slave.clone(),
                link.clone(),
                true,
                poll_rx_master.clone(),
            ),
            process_mode: ProcessMode::Passive(poll_rx_master.clone()),
        },
    );

    let slave = Tty::new(
        terminal,
        super::TtyOrigin::Pty,
        TtyConfig {
            reader: PtyReader::new(
                master_to_slave_consumer,
                master_closed,
                poll_rx_master.clone(),
            ),
            writer: PtyWriter::new(
                slave_to_master,
                slave_to_master_consumer,
                poll_rx_master.clone(),
                link.clone(),
                false,
                poll_rx_slave.clone(),
            ),
            process_mode: ProcessMode::InterruptDriven {
                input: poll_rx_slave,
                output: None,
            },
        },
    );

    (master, slave, link)
}

#[cfg(all(test, not(axtest)))]
fn pty_preserves_mouse_escape_reports_for_test() -> bool {
    let buffer = Arc::new(HeapRb::new(PTY_BUF_SIZE));
    let mut producer = Prod::new(buffer.clone());
    let mut consumer = Cons::new(buffer);
    let report = b"\x1b[<0;1;1M";

    if write_pty_buffer(&mut producer, report) != report.len() {
        return false;
    }

    let mut buf = [0; 16];
    let read = read_pty_buffer(&mut consumer, &mut buf);
    &buf[..read] == report
}

#[cfg(all(test, not(axtest)))]
mod tests {
    use alloc::sync::Arc;
    use core::sync::atomic::{AtomicBool, Ordering};

    use super::{PtyLink, PtyLinkState, SlotAction};

    #[test]
    fn pty_preserves_mouse_escape_reports() {
        assert!(super::pty_preserves_mouse_escape_reports_for_test());
    }

    /// The orders that matter are the ones an open and the master's close can
    /// take against each other; the index may only go back when neither end
    /// can still reach the pty.
    #[test]
    fn a_slave_open_before_the_master_close_keeps_the_index() {
        let mut state = PtyLinkState::default();
        state.open(true).unwrap();
        state.open(false).unwrap();
        assert_eq!(state.close(true), SlotAction::Hide);
        assert_eq!(state.close(false), SlotAction::Release);
    }

    #[test]
    fn a_slave_opened_while_the_master_is_being_created_is_allowed() {
        let mut state = PtyLinkState::creating();
        state.open(false).unwrap();
        state.open(true).unwrap();
        assert_eq!(state.close(true), SlotAction::Hide);
        assert_eq!(state.close(false), SlotAction::Release);
    }

    #[test]
    fn a_creation_whose_master_never_opens_returns_the_index() {
        let mut state = PtyLinkState::creating();
        assert_eq!(state.abandon_creation(), SlotAction::Release);
        assert!(state.open(false).is_err());
    }

    #[test]
    fn an_abandoned_creation_keeps_the_index_for_a_slave_that_is_open() {
        let mut state = PtyLinkState::creating();
        state.open(false).unwrap();
        assert_eq!(state.abandon_creation(), SlotAction::Hide);
        assert_eq!(state.close(false), SlotAction::Release);
    }

    #[test]
    fn abandoning_after_the_master_opened_changes_nothing() {
        let mut state = PtyLinkState::creating();
        state.open(true).unwrap();
        assert_eq!(state.abandon_creation(), SlotAction::Keep);
        assert_eq!(state.close(true), SlotAction::Release);
    }

    fn link() -> PtyLink {
        PtyLink::new(
            Arc::new(AtomicBool::new(false)),
            Arc::new(AtomicBool::new(false)),
        )
    }

    #[test]
    fn a_slave_reopened_while_the_master_stays_open_is_no_longer_hung_up() {
        let link = link();
        link.opening(true).unwrap();
        link.opening(false).unwrap();
        link.closing(false);
        assert!(link.slave_closed.load(Ordering::Acquire));
        link.opening(false).unwrap();
        assert!(!link.slave_closed.load(Ordering::Acquire));
    }

    #[test]
    fn the_hangup_follows_the_last_descriptor_of_an_end() {
        let link = link();
        link.opening(true).unwrap();
        link.opening(false).unwrap();
        link.opening(false).unwrap();
        link.closing(false);
        assert!(!link.slave_closed.load(Ordering::Acquire));
        link.closing(false);
        assert!(link.slave_closed.load(Ordering::Acquire));
    }

    #[test]
    fn a_slave_open_after_the_master_close_is_refused() {
        let mut state = PtyLinkState::default();
        state.open(true).unwrap();
        assert_eq!(state.close(true), SlotAction::Release);
        assert!(state.open(false).is_err());
    }

    #[test]
    fn the_index_returns_only_after_the_last_open_of_each_end() {
        let mut state = PtyLinkState::default();
        state.open(true).unwrap();
        state.open(false).unwrap();
        state.open(false).unwrap();
        assert_eq!(state.close(false), SlotAction::Keep);
        assert_eq!(state.close(true), SlotAction::Hide);
        assert_eq!(state.close(false), SlotAction::Release);
    }

    #[test]
    fn a_master_that_outlives_its_slave_keeps_the_index() {
        let mut state = PtyLinkState::default();
        state.open(true).unwrap();
        state.open(false).unwrap();
        assert_eq!(state.close(false), SlotAction::Keep);
        assert_eq!(state.close(true), SlotAction::Release);
    }

    #[test]
    fn a_pty_whose_slave_never_opened_frees_the_index() {
        let mut state = PtyLinkState::default();
        state.open(true).unwrap();
        assert_eq!(state.close(true), SlotAction::Release);
    }
}
