/* Chip wording that must stay readable in full. A hint wider than the chip's single line is
   split over two lines (the two-line chip is wider): at the last break whose first part fits,
   so the outcome ("本段已取消", "请查看其识别设置") gets a line of its own instead of being cut.
   Pure (the width function is passed in), so it is tested without a canvas. */

const BREAKS = new Set(['，', '；', '：', '。', ',', ';', ':']);

/** `width`: the rendered width of a string; `line`: the one-line chip's text column (356 px
    chip less orb, gaps and padding); `wide`: the two-line chip's (432 px). Short text stays on
    one line (no `detail`). */
export function splitHint(text: string, width: (s: string) => number, line = 266, wide = 342): { hint: string; detail?: string } {
  if (!text || width(text) <= line) return { hint: text };
  const chars = Array.from(text);
  for (let i = chars.length - 2; i > 0; i--) {
    if (!BREAKS.has(chars[i])) continue;
    const first = chars.slice(0, i).join('');
    if (width(first) <= wide) {
      const rest = chars.slice(i + 1).join('').trim();
      return rest ? { hint: first, detail: rest } : { hint: first };
    }
  }
  // No break that fits: as many characters as the line holds, the rest below (cut there if need be).
  let cut = chars.length;
  while (cut > 1 && width(chars.slice(0, cut).join('')) > wide) cut--;
  const rest = chars.slice(cut).join('');
  return rest ? { hint: chars.slice(0, cut).join(''), detail: rest } : { hint: text };
}

/* The shell's own words for an exit (core_client.rs): said by the capsule in its fuller form. */
const SHELL_EXIT = ['点声核心意外退出，正在自动重启…', '点声核心已退出'];

/** The chip for a core that exited mid-session ('core_exit'): the core's own reason when it gave
    one (its 'fatal', e.g. another core already running), and always that the recording did not
    finish. */
export function coreExitChip(data: { message?: unknown; restarting?: unknown; code?: unknown } | null | undefined): string {
  const reason = typeof data?.message === 'string' ? data.message.trim() : '';
  if (reason && !SHELL_EXIT.includes(reason)) return `${reason.replace(/[。…]+$/, '')}，本段未完成`;
  return data?.restarting ? '点声核心意外退出，本段未完成，正在自动重启' : '点声核心已退出，本段未完成';
}
