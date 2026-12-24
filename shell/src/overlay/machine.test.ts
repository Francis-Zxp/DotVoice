import { describe, expect, it } from 'vitest';
import { initial, reduce, shownText, type Event, type Model } from './machine';

const run = (events: Event[], start: Model = initial) => events.reduce(reduce, start);
const mode = (value: Model['mode'], pending: Model['pending'] = null): Event => ({ type: 'mode', value, pending, armed: true, source: 'key' });

describe('capsule machine', () => {
  it('shows a chip for every mode in the cycle and hides it on its own timer', () => {
    let m = run([mode('notes')]);
    expect(m.view).toBe('chip');
    expect(m.chip).toMatchObject({ kind: 'mode', mode: 'notes', pending: false });
    expect(m.timer).toEqual({ ms: 3200, then: 'hide' });
    const stale = reduce(m, { type: 'timeout', token: m.token - 1 });
    expect(stale.view).toBe('chip');
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m.view).toBe('hidden');
    m = reduce(m, mode('present'));
    expect(m.chip?.mode).toBe('present');
    expect(m.timer?.ms).toBe(1800);
    m = reduce(m, mode('input'));
    expect(m.chip?.mode).toBe('input');
  });

  it('a tool change shows a tool chip, but never over a live session', () => {
    let m = run([mode('present'), { type: 'tool', tool: 'spotlight' }]);
    expect(m.chip).toMatchObject({ kind: 'tool' });
    expect(m.tool).toBe('spotlight');
    m = run([{ type: 'state', phase: 'recording', at: 1 }, { type: 'tool', tool: 'laser' }], m);
    expect(m.view).toBe('live');
    expect(m.tool).toBe('laser');
  });

  it('input sessions stay compact and show the live preview, then the final text', () => {
    let m = run([{ type: 'state', phase: 'recording', at: 1 }, { type: 'partial', text: '创建一个', source: 'remote' }]);
    expect(m.view).toBe('live');
    expect(m.text).toBe('创建一个');
    m = run([{ type: 'result', destination: 'input', text: '创建一个函数。', at: 2 }, { type: 'partial', text: '迟到的预览', source: 'remote' }], m);
    expect(m.done).toBe(true);
    expect(m.final).toBe(true);
    expect(m.text).toBe('创建一个函数。');
    expect(m.timer?.then).toBe('hide');
  });

  it('note sessions grow with the preview, are not split, and collapse after saving', () => {
    let m = run([
      mode('notes'),
      { type: 'state', phase: 'starting', at: 3 },
      { type: 'state', phase: 'recording', at: 4 },
      { type: 'partial', text: '第一句', source: 'remote' },
      { type: 'partial', text: '第一句 第二句', source: 'remote' },
    ], { ...initial, linger: 5 });
    expect(m.view).toBe('note');
    expect(m.startedAt).toBe(4);
    expect(m.text).toBe('第一句 第二句');
    expect(m.timer).toBeNull();
    m = run([{ type: 'state', phase: 'processing', at: 5 }, { type: 'result', destination: 'notes', text: '第一句，第二句。', at: 6 }], m);
    expect(m.done).toBe(true);
    expect(m.savedAt).toBe(6);
    expect(m.timer).toEqual({ ms: 5000, then: 'collapse' });
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m.view).toBe('chip');
    expect(m.chip?.kind).toBe('saved');
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m.view).toBe('hidden');
  });

  it('a note whose recognition broke off never reads as simply saved', () => {
    // Its card collapses to a chip that says so; without a card the chip comes at once. Read long enough.
    let m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 }, { type: 'state', phase: 'processing', at: 2 },
      { type: 'result', destination: 'notes', text: '只有前半段', at: 3, interrupted: true }]);
    expect(m).toMatchObject({ view: 'note', interrupted: true, savedAt: 3 });
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m.chip).toMatchObject({ kind: 'saved', text: 'interrupted' });
    expect(m.timer!.ms).toBeGreaterThan(3000);
    m = run([{ type: 'result', destination: 'notes', text: '只有前半段', at: 3, interrupted: true }]);
    expect(m.chip).toMatchObject({ kind: 'saved', text: 'interrupted' });
    // The next recording is its own.
    m = run([mode('notes'), { type: 'state', phase: 'recording', at: 4 }], m);
    expect(m.interrupted).toBe(false);
    m = run([{ type: 'state', phase: 'processing', at: 5 }, { type: 'result', destination: 'notes', text: '整段', at: 6 }], m);
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m.chip).toMatchObject({ kind: 'saved', text: '' });
  });

  it('a new recording clears the previous text', () => {
    let m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 }, { type: 'result', destination: 'notes', text: '旧的', at: 2 }]);
    m = run([{ type: 'state', phase: 'idle', at: 3 }, { type: 'state', phase: 'recording', at: 4 }], m);
    expect(m.text).toBe('');
    expect(m.final).toBe(false);
    expect(m.startedAt).toBe(4);
  });

  it('a switch during a session becomes a badge; pinning keeps the note open', () => {
    let m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 }, mode('notes', 'present')]);
    expect(m.view).toBe('note');
    expect(m.pending).toBe('present');
    m = run([{ type: 'pin' }, { type: 'result', destination: 'notes', text: 't', at: 2 }], m);
    expect(m.timer).toBeNull();
    m = run([{ type: 'state', phase: 'idle', at: 3 }], m);
    expect(m.view).toBe('note');
    m = reduce(m, { type: 'dismiss' });
    expect(m.view).toBe('hidden');
  });

  it('a switch right after saving replaces the lingering note with the chip', () => {
    let m = run([
      mode('notes'),
      { type: 'state', phase: 'recording', at: 1 },
      { type: 'result', destination: 'notes', text: 't', at: 2 },
      { type: 'state', phase: 'idle', at: 3 },
      mode('present'),
    ]);
    expect(m.view).toBe('chip');
    expect(m.chip?.mode).toBe('present');
    m = run([{ type: 'state', phase: 'recording', at: 4 }], m);
    expect(m.view).toBe('live');
  });

  it('a ⑦ quick note looks like a note even in input mode', () => {
    let m = run([{ type: 'state', phase: 'starting', at: 1, destination: 'notes' }, { type: 'state', phase: 'recording', at: 2, destination: 'notes' }]);
    expect(m.mode).toBe('input');
    expect(m.view).toBe('note');
    expect(m.sessionMode).toBe('notes');
    m = run([mode('notes'), { type: 'state', phase: 'recording', at: 3, destination: 'input' }]);
    expect(m.view).toBe('live');
    expect(m.sessionMode).toBe('input');
  });

  it('the drag lock is announced while held and when released, but never over a session', () => {
    let m = run([{ type: 'drag', locked: true }]);
    expect(m.chip?.kind).toBe('drag');
    expect(m.timer?.ms).toBe(15000);
    m = reduce(m, { type: 'drag', locked: false });
    expect(m.chip?.kind).toBe('drop');
    m = run([{ type: 'state', phase: 'recording', at: 1 }, { type: 'drag', locked: true }]);
    expect(m.view).toBe('live');
  });

  it('silence and empty transcripts end in a "nothing heard" chip, not a saved note', () => {
    let m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 }, { type: 'empty' }, { type: 'state', phase: 'idle', at: 2 }]);
    expect(m.view).toBe('chip');
    expect(m.chip?.kind).toBe('empty');
    m = run([{ type: 'state', phase: 'recording', at: 3, destination: 'notes' }, { type: 'result', destination: 'notes', text: '收到。转写内容为空', at: 4, skipped: true }], m);
    expect(m.chip).toMatchObject({ kind: 'empty', text: 'skipped' });
    expect(m.savedAt).toBeNull();
  });

  it('an input result with no words never reads as typed', () => {
    let m = run([{ type: 'state', phase: 'recording', at: 1 }, { type: 'state', phase: 'processing', at: 2 },
      { type: 'result', destination: 'input', text: '', at: 3, empty: true }]);
    expect(m.view).toBe('chip');
    expect(m.chip).toMatchObject({ kind: 'empty', text: 'unrecognized' });
    expect(m.done).toBe(true);
    expect(m.timer).toEqual({ ms: 1900, then: 'hide' });
    // The hotkey bridge's empty text means "handed over", not "nothing heard".
    m = run([{ type: 'state', phase: 'recording', at: 4 }, { type: 'result', destination: 'input', text: '', at: 5, empty: true, external: '闪电说' }], m);
    expect(m.view).toBe('live');
    expect(m.external).toBe('闪电说');
  });

  it('a note that could not be written never reads as saved', () => {
    let m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 }, { type: 'state', phase: 'processing', at: 2 },
      { type: 'result', destination: 'notes', text: '记一下', at: 3, noteError: true }]);
    expect(m.view).toBe('chip');
    expect(m.chip).toMatchObject({ kind: 'unsaved', mode: 'notes' });
    expect(m.text).toBe('记一下');
    expect(m.savedAt).toBeNull();
    expect(m.timer).toEqual({ ms: 4200, then: 'hide' });
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m.view).toBe('hidden');   // not the "已保存" chip of a collapsing note
  });

  it('a connection error after partial note text never claims the note was saved', () => {
    let m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 },
      { type: 'partial', text: '尚未定稿的想法', source: 'cloud' },
      { type: 'state', phase: 'error', at: 2, message: '连接已断开' }]);
    expect(m.view).toBe('chip');
    expect(m.chip).toMatchObject({ kind: 'error', text: '连接已断开' });
    expect(m.savedAt).toBeNull();
    expect(m.timer?.then).toBe('hide');
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m.view).toBe('hidden');
  });

  it('a completed pinned note remains saved across a later connection error', () => {
    const m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 },
      { type: 'pin' }, { type: 'result', destination: 'notes', text: '已保存的想法', at: 2 },
      { type: 'state', phase: 'error', at: 3, message: '连接已断开' }]);
    expect(m).toMatchObject({ view: 'note', savedAt: 2, final: true, pinned: true });
    expect(m.timer).toBeNull();
  });

  it('a dismissed note stays dismissed when whisper boosting begins mid-recording', () => {
    let m = run([mode('notes'), { type: 'state', phase: 'starting', at: 1 }, { type: 'state', phase: 'recording', at: 2 },
      { type: 'partial', text: '第一句', source: 'cloud' }, { type: 'dismiss' }]);
    expect(m.view).toBe('hidden');
    m = reduce(m, { type: 'state', phase: 'recording', at: 9, whisper: true });
    expect(m).toMatchObject({ view: 'hidden', text: '第一句', startedAt: 2, whisper: true, timer: null });
    // The next session shows its card again.
    m = run([{ type: 'result', destination: 'notes', text: '第一句。', at: 10 }, { type: 'state', phase: 'idle', at: 11 },
      { type: 'state', phase: 'recording', at: 12 }], m);
    expect(m).toMatchObject({ view: 'note', text: '', startedAt: 12, whisper: false });
  });

  it('a core that exits mid-session ends the card on a chip that says so; a pinned note stays', () => {
    // Overlay maps core_exit to a disconnected state marked lost: the restarted core never says idle.
    const lost: Event = { type: 'state', phase: 'disconnected', at: 2, lost: true, message: '点声核心意外退出，本段未完成，正在自动重启' };
    for (const session of [[mode('notes')], [mode('input')]] as Event[][]) {
      const m = run([...session, { type: 'state', phase: 'recording', at: 1 }, lost]);
      expect(m).toMatchObject({ view: 'chip', done: true, chip: { kind: 'failed', text: '点声核心意外退出，本段未完成，正在自动重启' } });
      expect(m.timer).toEqual({ ms: 3400, then: 'hide' });
    }
    // A cancel (disconnected without lost) still hides at once.
    let m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 }, { type: 'state', phase: 'disconnected', at: 2 }]);
    expect(m.view).toBe('hidden');
    m = run([{ type: 'state', phase: 'recording', at: 3 }, { type: 'pin' }, { ...lost, at: 4 }], m);
    expect(m).toMatchObject({ view: 'note', pinned: true, done: false });
    // Not busy: a lost core changes nothing on screen.
    expect(run([lost]).view).toBe('hidden');
  });

  it('an unfinished pinned note that was cancelled can be unpinned and then goes', () => {
    let m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 }, { type: 'pin' },
      { type: 'state', phase: 'disconnected', at: 2 }, { type: 'state', phase: 'idle', at: 3 }]);
    expect(m).toMatchObject({ view: 'note', done: false, pinned: true, timer: null });
    m = reduce(m, { type: 'pin', value: false });
    expect(m).toMatchObject({ view: 'note', pinned: false, timer: { ms: 1200, then: 'hide' } });
    expect(reduce(m, { type: 'timeout', token: m.token }).view).toBe('hidden');
    // While the recording still runs, unpinning keeps the note.
    m = run([{ type: 'state', phase: 'recording', at: 4 }, { type: 'pin' }, { type: 'pin' }], m);
    expect(m).toMatchObject({ view: 'note', pinned: false, timer: null });
  });

  it('a pin belongs to its note: an input session unpins it, a following note keeps it', () => {
    const pinned = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 }, { type: 'pin' },
      { type: 'result', destination: 'notes', text: '固定的便签', at: 2 }, { type: 'state', phase: 'idle', at: 3 }]);
    expect(pinned).toMatchObject({ view: 'note', pinned: true });
    // The next session is a note: it stays pinned (the user asked for the card to stay).
    expect(run([{ type: 'state', phase: 'recording', at: 4 }], pinned)).toMatchObject({ view: 'note', pinned: true });
    // An input session: the live card is never pinned, a switch shows its chip, and so does the next note.
    let m = run([mode('input'), { type: 'state', phase: 'recording', at: 4 }], pinned);
    expect(m).toMatchObject({ view: 'live', pinned: false });
    m = run([{ type: 'result', destination: 'input', text: '好。', at: 5 }, mode('present')], m);
    expect(m.chip).toMatchObject({ kind: 'mode', mode: 'present' });
    m = run([mode('notes'), { type: 'timeout', token: m.token }, { type: 'state', phase: 'recording', at: 6 },
      { type: 'result', destination: 'notes', text: '下一条', at: 7 }], m);
    expect(m).toMatchObject({ view: 'note', pinned: false, timer: { ms: 5000, then: 'collapse' } });
  });

  it('closing a pinned note says the administrator-window notice it held back', () => {
    let m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 }, { type: 'pin' },
      { type: 'result', destination: 'notes', text: '固定的便签', at: 2 }, { type: 'elevated' }]);
    expect(m.blockedLater).toBe(true);
    m = reduce(m, { type: 'dismiss' });
    expect(m).toMatchObject({ view: 'chip', chip: { kind: 'elevated' }, blockedLater: false, pinned: false, timer: { ms: 5200 } });
    // A card dismissed mid-recording stays out of the way.
    m = run([{ type: 'state', phase: 'idle', at: 3 }, { type: 'state', phase: 'recording', at: 4 }, { type: 'elevated' }, { type: 'dismiss' }], m);
    expect(m.view).toBe('hidden');
  });

  it('a pin from a card fading out never pins the chip that replaced it', () => {
    const note = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 }]);
    const expected = { session: note.session, token: note.token };
    const chip = reduce(note, { type: 'empty' });
    expect(chip.view).toBe('chip');
    expect(reduce(chip, { type: 'pin', value: true, expected })).toBe(chip);
    expect(reduce(chip, { type: 'pin', value: true })).toBe(chip);
    expect(reduce(note, { type: 'pin', value: true, expected }).pinned).toBe(true);
  });

  it('a wizard test and a failed recording each end on their own chip, never silently', () => {
    let m = run([{ type: 'state', phase: 'recording', at: 1 }, { type: 'state', phase: 'processing', at: 2 }, { type: 'test' },
      { type: 'state', phase: 'idle', at: 3 }]);
    expect(m.view).toBe('chip');
    expect(m.chip?.kind).toBe('test');
    expect(m.timer?.then).toBe('hide');
    m = run([{ type: 'state', phase: 'recording', at: 4 }, { type: 'state', phase: 'processing', at: 5 },
      { type: 'failed', message: '与豆包语音的连接中断，本段未完成' }, { type: 'state', phase: 'idle', at: 6 }], m);
    expect(m.chip).toMatchObject({ kind: 'failed', text: '与豆包语音的连接中断，本段未完成' });
    expect(m.phase).toBe('idle');
    m = run([{ type: 'config', enabled: false, onSwitch: true, linger: 5 }, { type: 'failed', message: 'x' }, { type: 'test' }]);
    expect(m.view).toBe('hidden');
  });

  it('whisper is a session flag: kept when later events omit it, reset by the next session', () => {
    let m = run([{ type: 'state', phase: 'starting', at: 1, whisper: true }, { type: 'state', phase: 'recording', at: 2 }]);
    expect(m.view).toBe('live');
    expect(m.whisper).toBe(true);
    m = run([{ type: 'partial', text: '小声说', source: 'remote' }, { type: 'state', phase: 'processing', at: 3 }], m);
    expect(m.whisper).toBe(true);
    m = run([{ type: 'result', destination: 'input', text: '小声说。', at: 4 }, { type: 'state', phase: 'idle', at: 5 }], m);
    expect(m.whisper).toBe(true);
    m = run([{ type: 'state', phase: 'recording', at: 6 }], m);
    expect(m.whisper).toBe(false);
    m = run([{ type: 'state', phase: 'recording', at: 7, whisper: true }], m);
    expect(m.whisper).toBe(true);
    m = run([{ type: 'state', phase: 'recording', at: 8, whisper: false }], m);
    expect(m.whisper).toBe(false);
  });

  /* A pen far from its receiver loses or repeats ⑦ reports: switches arrive in bursts,
     late, or straddling the chip's own timeout. The model must always end on the latest
     switch with a complete chip (0.10.6 "empty capsule" was the view, not the model). */
  it('a burst of switches settles on the last one; older timers are stale', () => {
    let m = run([mode('notes'), mode('present'), mode('input')]);
    expect(m).toMatchObject({ view: 'chip', mode: 'input', chip: { kind: 'mode', mode: 'input', pending: false, text: '' } });
    expect(m.timer).toEqual({ ms: 1800, then: 'hide' });
    for (const stale of [m.token - 1, m.token - 2]) expect(reduce(m, { type: 'timeout', token: stale }).view).toBe('chip');
    // A repeated report only refreshes the chip and restarts its timer.
    const before = m.token;
    m = reduce(m, mode('input'));
    expect(m.chip).toMatchObject({ kind: 'mode', mode: 'input' });
    expect(m.token).toBe(before + 1);
    expect(reduce(m, { type: 'timeout', token: before }).view).toBe('chip');
    expect(reduce(m, { type: 'timeout', token: m.token }).view).toBe('hidden');
  });

  it('a switch landing just after the chip timed out shows the new chip in full', () => {
    let m = run([mode('present')]);
    const first = m.token;
    m = reduce(m, { type: 'timeout', token: first });
    expect(m).toMatchObject({ view: 'hidden', chip: null, timer: null });
    m = run([mode('input'), { type: 'timeout', token: first }], m);
    expect(m).toMatchObject({ view: 'chip', chip: { kind: 'mode', mode: 'input', pending: false }, timer: { ms: 1800, then: 'hide' } });
    // …also when the hidden card was a tool chip, and when a second late report follows.
    m = run([{ type: 'tool', tool: 'spotlight' }], m);
    m = run([{ type: 'timeout', token: m.token }, mode('present'), mode('notes')], m);
    expect(m).toMatchObject({ view: 'chip', mode: 'notes', tool: 'spotlight', chip: { kind: 'mode', mode: 'notes' }, timer: { ms: 3200 } });
  });

  it('switches interleaved with a session: badge while busy, chip for the switch applied at the end', () => {
    let m = run([
      mode('input'),
      { type: 'state', phase: 'starting', at: 1 },
      { type: 'state', phase: 'recording', at: 2 },
      mode('input', 'notes'), // ⑦ while recording: deferred
      mode('input', 'present'), // repeated report cycles the deferred target
    ]);
    expect(m).toMatchObject({ view: 'live', chip: null, mode: 'input', pending: 'present' });
    m = run([
      { type: 'state', phase: 'processing', at: 3 },
      { type: 'result', destination: 'input', text: '好。', at: 4 },
      { type: 'state', phase: 'idle', at: 5 },
      mode('present'), // the core applies the deferred switch once idle
    ], m);
    expect(m).toMatchObject({ view: 'chip', mode: 'present', pending: null, chip: { kind: 'mode', mode: 'present', pending: false } });
    // A new recording right after takes over from the chip at once.
    m = run([{ type: 'state', phase: 'recording', at: 6 }], m);
    expect(m).toMatchObject({ view: 'live', chip: null, sessionMode: 'present', text: '' });
  });

  it('random bursts of core events never leave a chip without copy, and the last switch wins', () => {
    let seed = 20261012;
    const rand = () => ((seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648);
    const pick = <T,>(xs: readonly T[]) => xs[Math.floor(rand() * xs.length)];
    const MODES = ['input', 'notes', 'present'] as const;
    // 'wait': a session that never left 'starting' says why it ended (B13), never a silent fold.
    const KINDS = ['mode', 'tool', 'saved', 'error', 'drag', 'drop', 'empty', 'wait'];
    const next = (m: Model): Event => {
      const r = rand();
      if (r < .35) return mode(pick(MODES), rand() < .2 ? pick(MODES) : null);
      if (r < .42) return { type: 'tool', tool: pick(['mouse', 'laser', 'spotlight', 'magnifier'] as const) };
      if (r < .66) return { type: 'state', phase: pick(['starting', 'recording', 'processing', 'idle', 'idle', 'disconnected', 'error'] as const), at: 1, destination: rand() < .3 ? 'notes' : undefined };
      if (r < .74) return { type: 'result', destination: pick(['input', 'notes'] as const), text: 't', at: 2, skipped: rand() < .15 };
      if (r < .8) return { type: 'empty' };
      if (r < .85) return { type: 'drag', locked: rand() < .5 };
      if (r < .9) return { type: 'partial', text: 'p', source: 'remote' };
      if (r < .93) return { type: 'pin' };
      return { type: 'timeout', token: rand() < .7 ? m.token : m.token - 1 };
    };
    for (let i = 0; i < 400; i++) {
      let m: Model = initial;
      for (let k = 0; k < 24; k++) {
        m = reduce(m, next(m));
        if (m.view === 'hidden') expect(m.chip).toBeNull();
        if (m.view === 'chip') {
          expect(KINDS).toContain(m.chip?.kind);
          expect(MODES).toContain(m.chip?.mode);
          expect(typeof m.chip?.text).toBe('string');
        }
      }
      // Whatever came before, a switch outside a running session ends on its chip.
      const busy = (m.view === 'live' || m.view === 'note') && (!m.done || m.pinned);
      const last = pick(MODES);
      const end = reduce(m, mode(last));
      if (!busy) expect(end).toMatchObject({ view: 'chip', mode: last, chip: { kind: 'mode', mode: last } });
      else expect(end).toMatchObject({ view: m.view, mode: last });
    }
  });

  it('retired local or missing-source previews never appear, but final results do', () => {
    let m = run([{ type: 'state', phase: 'recording', at: 1 }, { type: 'partial', text: '创建一个', source: 'local' }]);
    expect(m.view).toBe('live');
    expect(m.text).toBe('');
    expect(shownText(m)).toBe('');
    m = reduce(m, { type: 'partial', text: '没有来源' });
    expect(m.source).toBeNull();
    m = reduce(m, { type: 'result', destination: 'input', text: '创建一个函数。', at: 3 });
    expect(shownText(m)).toBe('创建一个函数。');
  });

  it('OpenLess and cloud streams appear in a note and ignore late legacy previews', () => {
    for (const source of ['remote', 'cloud']) {
      const m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 }, { type: 'partial', text: '第一句', source }]);
      expect(m.view).toBe('note');
      expect(shownText(m)).toBe('第一句');
      expect(reduce(m, { type: 'partial', text: '迟到的猜测', source: 'local' })).toBe(m);
    }
  });

  it('the same explicit pin request from two screens cannot toggle the note back', () => {
    const m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 }, { type: 'pin', value: true }]);
    expect(m.pinned).toBe(true);
    expect(reduce(m, { type: 'pin', value: true })).toBe(m);
  });

  it('a partial arriving before the startup snapshot still restores the running note', () => {
    const m = run([{ type: 'partial', text: '比快照更新的实时文字', source: 'cloud' }, { type: 'snapshot', at: 100,
      snapshot: { destination: 'notes', pending_mode: null, armed: true, tool: 'laser',
        state: { phase: 'recording', message: '' }, live_text: '旧文字', live_source: 'cloud' },
      seen: { mode: false, state: false, tool: false, partial: true } }]);
    expect(m).toMatchObject({ view: 'note', phase: 'recording', mode: 'notes', armed: true, startedAt: 100,
      text: '比快照更新的实时文字', source: 'cloud' });
  });

  it('startup snapshots do not rewind newer mode, tool, phase or words', () => {
    const m = run([mode('notes'), { type: 'tool', tool: 'mouse' }, { type: 'state', phase: 'recording', at: 100 },
      { type: 'partial', text: '新文字', source: 'remote' }, { type: 'snapshot', at: 200,
        snapshot: { destination: 'input', pending_mode: null, armed: false, tool: 'laser',
          state: { phase: 'disconnected', message: '' }, live_text: '', live_source: null },
        seen: { mode: true, state: true, tool: true, partial: true } }]);
    expect(m).toMatchObject({ view: 'note', phase: 'recording', mode: 'notes', tool: 'mouse', armed: true,
      startedAt: 100, text: '新文字' });
  });

  it('a processing snapshot restores a card without pretending the note is already saved', () => {
    const m = run([{ type: 'snapshot', at: 100,
      snapshot: { destination: 'input', pending_mode: null, armed: true, tool: 'laser',
        state: { phase: 'processing', destination: 'notes', message: '' }, live_text: '正在整理', live_source: 'remote' },
      seen: { mode: false, state: false, tool: false, partial: false } }]);
    expect(m).toMatchObject({ view: 'note', phase: 'processing', done: false, savedAt: null, text: '正在整理' });
  });

  it('queued stale mirror actions cannot pin or dismiss the new recording in the same batch', () => {
    const old = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 },
      { type: 'result', destination: 'notes', text: '前一段', at: 2 }, { type: 'state', phase: 'idle', at: 3 }]);
    const expected = { session: old.session, token: old.token };
    for (const action of [{ type: 'dismiss', expected }, { type: 'pin', value: true, expected }] as Event[]) {
      const current = run([{ type: 'state', phase: 'starting', at: 4 }, { type: 'state', phase: 'recording', at: 5 }], old);
      expect(reduce(current, action)).toBe(current);
      expect(current).toMatchObject({ view: 'note', phase: 'recording', startedAt: 5, pinned: false, session: old.session + 1 });
    }
  });

  it('a pin or 收起 clicked while a PV60 note was warming still counts once its microphone is live', () => {
    // Taken from the card as the screen showed it (warming: no start time yet), reduced after 'live'.
    const warming = run([mode('notes'), { type: 'state', phase: 'starting', at: 1 }, { type: 'state', phase: 'recording', at: 2, mic: 'warming' }]);
    const expected = { session: warming.session, token: warming.token };
    for (const steps of [[{ type: 'state', phase: 'recording', at: 3, mic: 'live' }],
      [{ type: 'state', phase: 'recording', at: 3, mic: 'slow' }, { type: 'state', phase: 'recording', at: 4, mic: 'live' }]] as Event[][]) {
      const live = run(steps, warming);
      expect(live).toMatchObject({ view: 'note', mic: 'live', session: warming.session });
      expect(live.startedAt).not.toBeNull();
      expect(reduce(live, { type: 'pin', value: true, expected }).pinned).toBe(true);
      expect(reduce(live, { type: 'dismiss', expected }).view).toBe('hidden');
    }
    // Every new session is a new identity, also one that starts at the same moment.
    const next = run([{ type: 'state', phase: 'idle', at: 5 }, { type: 'state', phase: 'recording', at: 5 }], warming);
    expect(next.session).toBe(warming.session + 1);
  });

  it('a final note retains a bounded copy of its waveform for newly attached screens', () => {
    const envelope = Array.from({ length: 900 }, (_, i) => i / 900);
    const m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 },
      { type: 'result', destination: 'notes', text: '记住这个想法。', at: 2, envelope }]);
    // B21: the whole recording in 600 buckets (was: only its first 600 levels).
    expect(m.envelope).toHaveLength(600);
    expect(m.envelope?.[0]).toBeCloseTo((0 + 1 / 900) / 2);
    expect(m.envelope?.[599]).toBeCloseTo((898 + 899) / 2 / 900);
    envelope[0] = 1;
    expect(m.envelope?.[0]).toBeCloseTo(1 / 1800);
    // A short one is copied as it is.
    const short = [0.1, 0.2, 0.3];
    const copied = run([{ type: 'state', phase: 'idle', at: 3 }, { type: 'state', phase: 'recording', at: 4 },
      { type: 'result', destination: 'notes', text: '短。', at: 5, envelope: short }], m);
    expect(copied.envelope).toEqual(short);
    expect(copied.envelope).not.toBe(short);
    const next = run([{ type: 'state', phase: 'idle', at: 3 }, { type: 'state', phase: 'recording', at: 4 }], m);
    expect(next.envelope).toBeUndefined();
  });

  it('a session handed to another dictation app says so, and the next one forgets it', () => {
    let m = run([{ type: 'state', phase: 'recording', at: 1 }, { type: 'state', phase: 'processing', at: 2 },
      { type: 'result', destination: 'input', text: '', at: 3, external: '闪电说' }]);
    expect(m.done).toBe(true);
    expect(m.external).toBe('闪电说');
    expect(m.view).toBe('live');
    m = run([{ type: 'state', phase: 'idle', at: 4 }, { type: 'timeout', token: m.token }, { type: 'state', phase: 'recording', at: 5 }], m);
    expect(m.external).toBeUndefined();
    m = reduce(m, { type: 'result', destination: 'input', text: '自己输入的字。', at: 6 });
    expect(m.external).toBeUndefined();
  });

  it('an administrator window that dropped a click gets its own chip, never over a session', () => {
    let m = run([{ type: 'elevated' }]);
    expect(m.view).toBe('chip');
    expect(m.chip).toMatchObject({ kind: 'elevated' });
    expect(m.timer).toEqual({ ms: 5200, then: 'hide' });
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m.view).toBe('hidden');
    // Mid-recording: the session card stays; the notice follows once it has gone.
    m = run([{ type: 'state', phase: 'recording', at: 1 }, { type: 'elevated' }], m);
    expect(m.view).toBe('live');
    expect(m.blockedLater).toBe(true);
    m = run([{ type: 'result', destination: 'input', text: '好的。', at: 2 }, { type: 'state', phase: 'idle', at: 3 }], m);
    expect(m.view).toBe('live');
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m.chip).toMatchObject({ kind: 'elevated' });
    expect(m.blockedLater).toBe(false);
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m.view).toBe('hidden');
    // Cancelled sessions forget it.
    m = run([{ type: 'state', phase: 'recording', at: 4 }, { type: 'elevated' }, { type: 'state', phase: 'disconnected', at: 5 }], m);
    expect(m.view).toBe('hidden');
    expect(m.blockedLater).toBe(false);
    expect(run([{ type: 'config', enabled: false, onSwitch: true, linger: 5 }, { type: 'elevated' }]).view).toBe('hidden');
  });

  it('text an administrator window refused never reads as typed', () => {
    let m = run([{ type: 'state', phase: 'recording', at: 1 }, { type: 'state', phase: 'processing', at: 2 },
      { type: 'result', destination: 'input', text: '我要评论', at: 3, notTyped: 'elevated', copied: true }]);
    expect(m.view).toBe('chip');
    expect(m.chip).toMatchObject({ kind: 'kept', text: 'copied:elevated' });
    expect(m.text).toBe('我要评论');
    expect(m.timer).toEqual({ ms: 6000, then: 'hide' });
    m = run([{ type: 'result', destination: 'input', text: '我要评论', at: 4, notTyped: 'elevated', copied: false }]);
    expect(m.chip).toMatchObject({ kind: 'kept', text: ':elevated' });
    // A lock screen / UAC prompt refused the keystrokes: the reason travels with the chip.
    m = run([{ type: 'result', destination: 'input', text: '我要评论', at: 4, notTyped: 'refused', copied: true }]);
    expect(m.chip).toMatchObject({ kind: 'kept', text: 'copied:refused' });
    // A note is saved, not typed: never 'kept'.
    m = run([{ type: 'result', destination: 'notes', text: '记一下', at: 5, notTyped: 'elevated' }]);
    expect(m.chip?.kind).toBe('saved');
  });

  it('cancelling hides at once and a disabled capsule never appears', () => {
    let m = run([{ type: 'state', phase: 'recording', at: 1 }, { type: 'state', phase: 'disconnected', at: 2 }]);
    expect(m.view).toBe('hidden');
    m = run([{ type: 'config', enabled: false, onSwitch: true, linger: 5 }, mode('notes'), { type: 'state', phase: 'recording', at: 3 }]);
    expect(m.view).toBe('hidden');
  });

  it.each(['input', 'notes', 'present'] as const)('re-enabling the capsule restores the current %s recording and its live updates', (destination) => {
    let m = run([mode(destination), { type: 'state', phase: 'recording', at: 1 },
      { type: 'partial', text: '第一句', source: 'cloud' }]);
    const session = m.session;
    m = run([{ type: 'config', enabled: false, onSwitch: true, linger: 5 },
      { type: 'partial', text: '第一句 第二句', source: 'cloud' },
      { type: 'state', phase: 'recording', at: 2, whisper: true }], m);
    expect(m.view).toBe('hidden');
    m = reduce(m, { type: 'config', enabled: true, onSwitch: true, linger: 5 });
    const view = destination === 'notes' ? 'note' : 'live';
    expect(m).toMatchObject({ view, session, text: '第一句 第二句', startedAt: 1, whisper: true, timer: null });
    m = run([{ type: 'partial', text: '第三句', source: 'cloud' }, { type: 'state', phase: 'recording', at: 3, whisper: true }], m);
    expect(m).toMatchObject({ view, session, text: '第三句', startedAt: 1 });
  });

  it.each(['starting', 'processing'] as const)('re-enabling also restores a note still %s', (phase) => {
    const m = run([mode('notes'), { type: 'state', phase: 'starting', at: 1 },
      { type: 'state', phase, at: 2 }, { type: 'config', enabled: false, onSwitch: true, linger: 5 },
      { type: 'config', enabled: true, onSwitch: true, linger: 5 }]);
    expect(m).toMatchObject({ view: 'note', phase, done: false, timer: null });
  });

  it('a recording begun while disabled restores its own session when enabled', () => {
    const m = run([{ type: 'config', enabled: false, onSwitch: true, linger: 5 }, mode('notes'),
      { type: 'state', phase: 'starting', at: 1, destination: 'notes' },
      { type: 'state', phase: 'recording', at: 2, destination: 'notes' },
      { type: 'partial', text: '当前笔记', source: 'cloud' },
      { type: 'config', enabled: true, onSwitch: true, linger: 5 }]);
    expect(m).toMatchObject({ view: 'note', session: 1, sessionMode: 'notes', startedAt: 2, text: '当前笔记' });
  });

  it('disabling and enabling never reopens a session explicitly dismissed by the user', () => {
    const m = run([mode('notes'), { type: 'state', phase: 'recording', at: 1 }, { type: 'dismiss' },
      { type: 'config', enabled: false, onSwitch: true, linger: 5 },
      { type: 'config', enabled: true, onSwitch: true, linger: 5 },
      { type: 'partial', text: '仍在录音', source: 'cloud' }, { type: 'state', phase: 'recording', at: 2 }]);
    expect(m).toMatchObject({ view: 'hidden', text: '仍在录音', startedAt: 1 });
  });

  it.each([
    { type: 'result', destination: 'input', text: '已完成。', at: 3 },
    { type: 'empty' }, { type: 'test' }, { type: 'failed', message: '本段未完成' },
  ] as Event[])('an outcome ($type) received while disabled is never restored as a live recording', (outcome) => {
    const m = run([{ type: 'state', phase: 'recording', at: 1 },
      { type: 'config', enabled: false, onSwitch: true, linger: 5 },
      { type: 'state', phase: 'processing', at: 2 }, outcome,
      { type: 'config', enabled: true, onSwitch: true, linger: 5 }]);
    expect(m).toMatchObject({ view: 'hidden', done: true });
  });
});

const refusal = (over: Partial<Extract<Event, { type: 'refusal' }>> = {}): Event =>
  ({ type: 'refusal', reason: 'other_pen', title: 'BS-OH085 #1 · 请稍候', hint: 'PV60 正在录音，说完再按 ⑥', pen: 'BS-OH085 #1', ...over });
const recording = (at: number, over: Partial<Extract<Event, { type: 'state' }>> = {}): Event => ({ type: 'state', phase: 'recording', at, ...over });

describe('refused presses (plan §3)', () => {
  it('with no card on screen: a wait chip with the core\'s words, longer while a Baseus light is on', () => {
    let m = run([refusal({ reason: 'processing', title: '上一段还在识别', hint: '稍等几秒，识别完再按 ⑥', pen: 'BS-OH085 #1' })]);
    expect(m).toMatchObject({ view: 'chip', chip: { kind: 'wait', title: '上一段还在识别', text: '稍等几秒，识别完再按 ⑥', count: 1 }, timer: { ms: 2400, then: 'hide' } });
    expect(m.done).toBe(false);
    m = run([refusal({ latched: true })]);
    expect(m.timer).toEqual({ ms: 2800, then: 'hide' });
  });

  it('the same press repeated counts up per pen and reason (×N) and restarts the chip\'s timer', () => {
    let m = run([refusal()]);
    const first = m.token;
    m = reduce(m, refusal());
    expect(m.chip).toMatchObject({ kind: 'wait', count: 2 });
    expect(reduce(m, { type: 'timeout', token: first }).view).toBe('chip');
    m = reduce(m, refusal({ pen: 'BS-OH085 #2' }));
    expect(m.chip?.count).toBe(1);
    m = run([refusal({ pen: 'BS-OH085 #2' }), refusal({ pen: 'BS-OH085 #2', reason: 'paused', title: '语音输入已暂停' })], m);
    expect(m.chip).toMatchObject({ title: '语音输入已暂停', count: 1 });
    expect(reduce(m, { type: 'timeout', token: m.token }).view).toBe('hidden');
  });

  it('over a recording card: a pill beside it; the card\'s text, timer and token never move', () => {
    let m = run([recording(1), { type: 'partial', text: '正在说的话', source: 'cloud' }]);
    const card = { view: m.view, token: m.token, timer: m.timer, text: m.text, startedAt: m.startedAt };
    m = reduce(m, refusal({ quiet: true }));
    expect({ view: m.view, token: m.token, timer: m.timer, text: m.text, startedAt: m.startedAt }).toEqual(card);
    expect(m.satellite).toMatchObject({ kind: 'wait', title: 'BS-OH085 #1 · 请稍候', count: 1, ms: 2200 });
    const pill = m.satellite!.token;
    m = reduce(m, refusal({ quiet: true }));
    expect(m.satellite).toMatchObject({ count: 2 });
    expect(m.token).toBe(card.token);
    // The first pill's timer is stale; the current one ends the pill and only the pill.
    expect(reduce(m, { type: 'satellite_timeout', token: pill }).satellite).not.toBeNull();
    m = reduce(m, { type: 'satellite_timeout', token: m.satellite!.token });
    expect(m.satellite).toBeNull();
    expect({ view: m.view, token: m.token, timer: m.timer, text: m.text, startedAt: m.startedAt }).toEqual(card);
    // A note card too, and a pinned finished note; the pill goes when the card goes.
    m = run([mode('notes'), recording(2), { type: 'pin' }, { type: 'result', destination: 'notes', text: '记下了。', at: 3 }, refusal()]);
    expect(m).toMatchObject({ view: 'note', pinned: true, satellite: { kind: 'wait' } });
    expect(reduce(m, { type: 'dismiss' })).toMatchObject({ view: 'hidden', satellite: null });
  });

  it('a press refused at the start says why instead of folding a card that reads 正在听 (B13)', () => {
    // OpenLess busy with another app: starting, then idle with the reason.
    let m = run([{ type: 'state', phase: 'starting', at: 1 }, { type: 'state', phase: 'idle', at: 2, message: '另一台设备正在说话，请等它说完再按录音键' }]);
    expect(m).toMatchObject({ view: 'chip', done: true, chip: { kind: 'wait', title: '没有开始录音', text: '另一台设备正在说话，请等它说完再按录音键' } });
    expect(m.timer?.then).toBe('hide');
    // With the core's own refusal in between, its words are used.
    m = run([{ type: 'state', phase: 'starting', at: 3 }, refusal({ reason: 'engine_busy', title: '另一台设备正在说话', hint: '等它说完再按 ⑥' }),
      { type: 'state', phase: 'idle', at: 4 }], m);
    expect(m).toMatchObject({ view: 'chip', satellite: null, chip: { kind: 'wait', title: '另一台设备正在说话', text: '等它说完再按 ⑥' } });
    // A recording that ended without a result still folds (now frozen, see LiveView's 已中断).
    m = run([recording(5), { type: 'state', phase: 'idle', at: 9 }], m);
    expect(m).toMatchObject({ view: 'live', done: false, stoppedAt: 9, timer: { ms: 1200, then: 'hide' } });
  });

  it('a press refused at the start again and again counts up (×N), per pen and reason', () => {
    // OpenLess busy with another app: every press is starting → refusal(engine_busy) → idle.
    const busy = (at: number, pen = 'BS-OH085 #1'): Event[] => [{ type: 'state', phase: 'starting', at },
      refusal({ reason: 'engine_busy', title: '另一台设备正在说话', hint: '等它说完再按 ⑥', pen }), { type: 'state', phase: 'idle', at: at + 0.1 }];
    let m = run(busy(1));
    expect(m.chip).toMatchObject({ kind: 'wait', key: 'BS-OH085 #1|engine_busy', count: 1 });
    const first = m.token;
    m = run(busy(2), m);
    expect(m.chip).toMatchObject({ kind: 'wait', key: 'BS-OH085 #1|engine_busy', count: 2, title: '另一台设备正在说话' });
    expect(reduce(m, { type: 'timeout', token: first }).view).toBe('chip');  // the chip's timer restarted
    // The pill shown for the moment between the refusal and idle already counts on.
    const pill = run(busy(3).slice(0, 2), m);
    expect(pill.satellite).toMatchObject({ kind: 'wait', count: 3 });
    m = run(busy(3), m);
    expect(m.chip?.count).toBe(3);
    // Another pen, or the chip gone before the next press: a new run.
    expect(run(busy(4, 'PV60'), m).chip).toMatchObject({ key: 'PV60|engine_busy', count: 1 });
    m = run([{ type: 'timeout', token: m.token }, ...busy(9)], m);
    expect(m.chip?.count).toBe(1);
    // Any other chip in between (74 refused, 75 switched the pen's mic off, 74 again) ends the run.
    m = run([{ type: 'latch', kind: 'off', title: 'BS-OH085 笔麦已关闭' }, ...busy(11)], m);
    expect(m.chip?.count).toBe(1);
    // A press that went on to record ends it too.
    m = run([{ type: 'state', phase: 'starting', at: 12 }, recording(13), { type: 'state', phase: 'idle', at: 14 }, ...busy(15)], m);
    expect(m.chip?.count).toBe(1);
    // An older core that only says why at idle: the same press counts up as well.
    const plain: Event[] = [{ type: 'state', phase: 'starting', at: 20 }, { type: 'state', phase: 'idle', at: 21, message: '另一台设备正在说话，请等它说完再按录音键' }];
    expect(run([...plain, ...plain]).chip).toMatchObject({ kind: 'wait', key: 'start', count: 2 });
  });

  it('a disabled capsule shows no refusal at all', () => {
    expect(run([{ type: 'config', enabled: false, onSwitch: true, linger: 5 }, refusal(), { type: 'latch', kind: 'off', title: 'BS-OH085 笔麦已关闭' }]).view).toBe('hidden');
  });
});

describe('Baseus light (latch)', () => {
  it('the reminder waits for the result card, then shows once', () => {
    let m = run([recording(1), { type: 'state', phase: 'processing', at: 2 }, { type: 'result', destination: 'input', text: '好的。', at: 3 },
      { type: 'latch', kind: 'reminder', title: 'BS-OH085 笔灯还亮着', hint: '按一下 ⑥ 熄灭' }]);
    expect(m).toMatchObject({ view: 'live', done: true, latchLater: { title: 'BS-OH085 笔灯还亮着' } });
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m).toMatchObject({ view: 'chip', chip: { kind: 'latch', title: 'BS-OH085 笔灯还亮着', text: '按一下 ⑥ 熄灭' }, timer: { ms: 4000 }, latchLater: null });
    expect(reduce(m, { type: 'timeout', token: m.token }).view).toBe('hidden');
    // Nothing on screen: at once.
    expect(run([{ type: 'latch', kind: 'reminder', title: 'BS-OH085 笔灯还亮着', hint: '按一下 ⑥ 熄灭' }]).chip?.kind).toBe('latch');
  });

  it('the pen switching its mic off cancels a pending reminder and is confirmed briefly', () => {
    let m = run([recording(1), { type: 'result', destination: 'input', text: '好。', at: 2 }, { type: 'latch', kind: 'reminder', title: 'BS-OH085 笔灯还亮着' },
      { type: 'latch', kind: 'off', title: 'BS-OH085 笔麦已关闭', hint: '再按 ⑥ 开始说话' }]);
    expect(m).toMatchObject({ view: 'chip', chip: { kind: 'latch_off', title: 'BS-OH085 笔麦已关闭' }, latchLater: null, timer: { ms: 1800 } });
    // While another pen records: only the small pill.
    m = run([recording(3), { type: 'latch', kind: 'off', title: 'BS-OH085 笔麦已关闭' }], m);
    expect(m).toMatchObject({ view: 'live', satellite: { kind: 'off', title: 'BS-OH085 笔麦已关闭' } });
  });

  const reminder: Event = { type: 'latch', kind: 'reminder', title: 'BS-OH085 笔灯还亮着', hint: '按一下 ⑥ 熄灭', pen: 'BS-OH085 #1' };
  const pv60Session = (at: number, notes = false): Event[] => [{ type: 'state', phase: 'starting', at, ownerLabel: 'PV60', destination: notes ? 'notes' : 'input' },
    recording(at + 1, { ownerLabel: 'PV60' }), { type: 'state', phase: 'processing', at: at + 2 },
    { type: 'result', destination: notes ? 'notes' : 'input', text: '好的。', at: at + 3 }, { type: 'state', phase: 'idle', at: at + 4 }];

  it('a reminder still due when the next recording begins is said after that recording, not dropped', () => {
    // The core says it once, while the result card is still up; the next dictation starts at once.
    let m = run([...pv60Session(1), reminder, ...pv60Session(10).slice(0, 2)]);
    expect(m).toMatchObject({ view: 'live', done: false, latchLater: { title: 'BS-OH085 笔灯还亮着', pen: 'BS-OH085 #1' } });
    m = run(pv60Session(10).slice(2), m);
    expect(m).toMatchObject({ view: 'live', done: true });
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m).toMatchObject({ view: 'chip', chip: { kind: 'latch', title: 'BS-OH085 笔灯还亮着', text: '按一下 ⑥ 熄灭' }, latchLater: null });
    expect(reduce(m, { type: 'timeout', token: m.token }).view).toBe('hidden');
    // That recording cancelled: said at once instead of hiding.
    m = run([...pv60Session(20), reminder, ...pv60Session(30).slice(0, 2), { type: 'state', phase: 'disconnected', at: 32 }]);
    expect(m.chip).toMatchObject({ kind: 'latch', title: 'BS-OH085 笔灯还亮着' });
    // The latched pen itself records next (its light is that recording's): no reminder for it.
    m = run([...pv60Session(40), reminder, { type: 'state', phase: 'starting', at: 50, ownerLabel: 'BS-OH085 #1' }, recording(51, { ownerLabel: 'BS-OH085 #1' })]);
    expect(m.latchLater).toBeNull();
    // The pen reported its microphone off meanwhile: nothing left to say.
    m = run([...pv60Session(60), reminder, ...pv60Session(70).slice(0, 2), { type: 'latch', kind: 'off', title: 'BS-OH085 笔麦已关闭' }, ...pv60Session(70).slice(2)]);
    expect(reduce(m, { type: 'timeout', token: m.token }).view).toBe('hidden');
  });

  it('beside a pinned note the reminder is a pill once its session is over, never waiting for a dismiss', () => {
    // Arrives after the pinned note's own session: at once, as a pill (amber: a light is on).
    let m = run([mode('notes'), recording(1), { type: 'pin' }, { type: 'result', destination: 'notes', text: '固定的便签。', at: 2 },
      { type: 'state', phase: 'idle', at: 3 }, reminder]);
    expect(m).toMatchObject({ view: 'note', pinned: true, latchLater: null, satellite: { kind: 'latch', title: 'BS-OH085 笔灯还亮着', hint: '按一下 ⑥ 熄灭', latched: true, ms: 4000 } });
    expect(reduce(m, { type: 'satellite_timeout', token: m.satellite!.token })).toMatchObject({ view: 'note', pinned: true, satellite: null });
    // Waiting for a lingering note that is then pinned: at once beside it.
    m = run([mode('notes'), ...pv60Session(10, true), reminder]);
    expect(m).toMatchObject({ view: 'note', pinned: false, satellite: null, latchLater: { title: 'BS-OH085 笔灯还亮着' } });
    expect(reduce(m, { type: 'pin' })).toMatchObject({ view: 'note', pinned: true, latchLater: null, satellite: { kind: 'latch' } });
    // Due from an earlier recording when the next note is pinned mid-recording: beside it once that note is over.
    m = run([mode('notes'), ...pv60Session(30, true), reminder, ...pv60Session(40, true).slice(0, 2), { type: 'pin' }]);
    expect(m).toMatchObject({ view: 'note', pinned: true, done: false, satellite: null, latchLater: { title: 'BS-OH085 笔灯还亮着' } });
    m = run(pv60Session(40, true).slice(2), m);
    expect(m).toMatchObject({ view: 'note', pinned: true, done: true, latchLater: null, satellite: { kind: 'latch' } });
  });
});

describe('PV60 microphone and the timer', () => {
  it('warming: no timer yet; it starts when the microphone is live, and freezes at the tail', () => {
    let m = run([{ type: 'state', phase: 'starting', at: 1 }, recording(2, { mic: 'warming', ownerLabel: 'PV60' })]);
    expect(m).toMatchObject({ view: 'live', mic: 'warming', startedAt: null, ownerLabel: 'PV60' });
    m = reduce(m, recording(3, { mic: 'slow' }));
    expect(m).toMatchObject({ mic: 'slow', startedAt: null });
    const token = m.token, session = m.session;
    m = reduce(m, recording(4, { mic: 'live' }));
    expect(m).toMatchObject({ mic: 'live', startedAt: 4, stoppedAt: null });
    // The same card (same session and token): a pin or close click in flight still counts.
    expect([m.token, m.session]).toEqual([token, session]);
    m = reduce(m, recording(9, { mic: 'live', tail: true }));
    expect(m).toMatchObject({ tail: true, startedAt: 4, stoppedAt: 9 });
    m = reduce(m, { type: 'state', phase: 'processing', at: 10 });
    expect(m).toMatchObject({ mic: null, tail: false, stoppedAt: 9 });
  });

  it('a stop pressed before the microphone went live: the tail with no timer, and nothing claimed as heard', () => {
    let m = run([{ type: 'state', phase: 'starting', at: 1 }, recording(2, { mic: 'warming' }), recording(2.8, { mic: 'warming', tail: true })]);
    expect(m).toMatchObject({ view: 'live', mic: 'warming', tail: true, startedAt: null, stoppedAt: null, unheard: false });
    // The core still turns it 'slow' during the tail: it stays the tail.
    m = reduce(m, recording(3.2, { mic: 'slow', tail: true }));
    expect(m).toMatchObject({ mic: 'slow', tail: true, startedAt: null });
    m = reduce(m, { type: 'state', phase: 'processing', at: 3.4 });
    expect(m).toMatchObject({ mic: null, tail: false, startedAt: null, stoppedAt: null, unheard: true });
    // Live during the tail after all: heard.
    m = run([{ type: 'state', phase: 'idle', at: 4 }, { type: 'state', phase: 'starting', at: 5 }, recording(6, { mic: 'warming' }),
      recording(7, { mic: 'warming', tail: true }), recording(7.2, { mic: 'live', tail: true }), { type: 'state', phase: 'processing', at: 8 }], m);
    expect(m).toMatchObject({ unheard: false, startedAt: 7.2, stoppedAt: 7.2 });
    // A recognition restored from a snapshot (no timer either) was heard.
    const restored = run([{ type: 'snapshot', at: 100, seen: { mode: false, state: false, tool: false, partial: false },
      snapshot: { destination: 'input', pending_mode: null, armed: true, tool: 'laser', state: { phase: 'processing', message: '' }, live_text: '', live_source: null } }]);
    expect(restored).toMatchObject({ view: 'live', phase: 'processing', startedAt: null, unheard: false });
  });

  it('the timer stops when the recording stops, never counting through recognition (B17)', () => {
    let m = run([recording(1), { type: 'state', phase: 'processing', at: 5 }, { type: 'state', phase: 'processing', at: 6 }]);
    expect(m).toMatchObject({ startedAt: 1, stoppedAt: 5 });
    // A Baseus recording (no mic state) counts from its first recording event; the next session resets.
    m = run([{ type: 'result', destination: 'input', text: '好。', at: 7 }, { type: 'state', phase: 'idle', at: 8 }, recording(9)], m);
    expect(m).toMatchObject({ startedAt: 9, stoppedAt: null, ownerLabel: '' });
  });

  it('knows how many pens are online, from the snapshot and from instances events', () => {
    const pen = (id: string, present: boolean) => ({ id, model: 'baseus' as const, label: id, present, battery: null, last_used: null, active: false });
    let m = run([{ type: 'snapshot', at: 1, seen: { mode: false, state: false, tool: false, partial: false },
      snapshot: { destination: 'input', pending_mode: null, armed: true, tool: 'laser', state: { phase: 'idle', message: '' }, live_text: '', live_source: null,
        instances: [pen('a', true), pen('b', true), pen('c', false)] } }]);
    expect(m.pens).toBe(2);
    m = reduce(m, { type: 'pens', count: 1 });
    expect(m.pens).toBe(1);
  });
});

describe('capsule fixes (B18–B20)', () => {
  it('the switch deferred to the end of a session follows the typed-text card instead of replacing it (B18)', () => {
    let m = run([mode('input'), recording(1), mode('input', 'notes'), { type: 'state', phase: 'processing', at: 2 },
      { type: 'result', destination: 'input', text: '好。', at: 3 }, { type: 'state', phase: 'idle', at: 4 },
      { type: 'mode', value: 'notes', pending: null, armed: true, source: 'pending' }]);
    expect(m).toMatchObject({ view: 'live', done: true, mode: 'notes', modeLater: 'notes' });
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m).toMatchObject({ view: 'chip', chip: { kind: 'mode', mode: 'notes', pending: false }, timer: { ms: 3200 }, modeLater: null });
    // After a failed recording's chip too.
    m = run([mode('input'), recording(5), mode('input', 'notes'), { type: 'failed', message: '与豆包语音的连接中断，本段未完成' },
      { type: 'state', phase: 'idle', at: 6 }, { type: 'mode', value: 'notes', pending: null, armed: true, source: 'pending' }]);
    expect(m).toMatchObject({ view: 'chip', chip: { kind: 'failed' }, modeLater: 'notes' });
  });

  it('切换时显示 off: no tool chip either, the tool still changes (B19)', () => {
    const m = run([{ type: 'config', enabled: true, onSwitch: false, linger: 5 }, mode('present'), { type: 'tool', tool: 'spotlight' }]);
    expect(m).toMatchObject({ view: 'hidden', chip: null, tool: 'spotlight' });
  });

  it('a chip over a dismissed card keeps its timer through processing and later recording events (B20)', () => {
    // dismiss → a deferred-switch chip → stop: the chip still fades on its own.
    let m = run([mode('notes'), recording(1), { type: 'dismiss' }, mode('notes', 'present')]);
    expect(m).toMatchObject({ view: 'chip', timer: { ms: 1800 } });
    const token = m.token;
    m = reduce(m, { type: 'state', phase: 'processing', at: 2 });
    expect(m).toMatchObject({ view: 'chip', timer: { ms: 1800 }, token });
    expect(reduce(m, { type: 'timeout', token }).view).toBe('hidden');
    // dismiss → a tool chip → whisper boosting begins: the dismissed note never comes back.
    m = run([mode('present'), { type: 'state', phase: 'starting', at: 3, destination: 'notes' }, recording(4, { destination: 'notes' }), { type: 'dismiss' },
      { type: 'tool', tool: 'laser' }, recording(5, { whisper: true })]);
    expect(m).toMatchObject({ view: 'chip', chip: { kind: 'tool' }, timer: { ms: 1500 } });
    m = reduce(m, { type: 'timeout', token: m.token });
    expect(m.view).toBe('hidden');
    expect(reduce(m, recording(6, { whisper: true })).view).toBe('hidden');
  });

  it('a loud end of a long note still shows at its end (B21)', () => {
    const envelope = Array.from({ length: 1800 }, (_, i) => (i >= 1500 ? 0.9 : 0.01));
    const m = run([mode('notes'), recording(1), { type: 'result', destination: 'notes', text: '长笔记。', at: 2, envelope }]);
    expect(m.envelope).toHaveLength(600);
    expect(Math.max(...m.envelope!.slice(500))).toBeCloseTo(0.9);
    expect(Math.max(...m.envelope!.slice(0, 499))).toBeCloseTo(0.01);
  });
});
