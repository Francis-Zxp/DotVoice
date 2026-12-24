import type { OpenLessStatus } from './types';

/** OpenLess's remote input as far as DotVoice can tell. `remote_input` is null when its settings
    cannot be read (a version that keeps them elsewhere, a file being written): then a live
    connection still proves it is on, and otherwise nothing is claimed - 0.14.12 said "未开" for
    OpenLess 2.0.5, whose settings had moved into its database. */
export type RemoteInput = 'on' | 'off' | 'unpaired' | 'unknown';

export function remoteInput(status: OpenLessStatus): RemoteInput {
  if (status.remote_input === false) return 'off';
  if (!status.paired) return 'unpaired';
  if (status.remote_input === true || status.connected) return 'on';
  return 'unknown';
}
