import { describe, expect, it } from 'vitest';
import { remoteInput } from './openless';
import type { OpenLessStatus } from './types';

const status = (patch: Partial<OpenLessStatus>): OpenLessStatus => ({
  installed: true, running: true, remote_input: true, paired: true, port: 8443, active: true, connected: false, ...patch,
});

describe('OpenLess remote input', () => {
  it('says what its settings say', () => {
    expect(remoteInput(status({}))).toBe('on');
    expect(remoteInput(status({ remote_input: false }))).toBe('off');
    expect(remoteInput(status({ paired: false }))).toBe('unpaired');
  });

  it('claims nothing it cannot read - unless a live connection proves it is on', () => {
    // OpenLess 2.0.5 moved its settings into its database: 0.14.12 read nothing there and said "未开".
    expect(remoteInput(status({ remote_input: null }))).toBe('unknown');
    expect(remoteInput(status({ remote_input: null, connected: true }))).toBe('on');
    expect(remoteInput(status({ remote_input: false, connected: true }))).toBe('off');
  });
});
