import { afterEach, describe, expect, it, vi } from 'vitest';
import { blockedChip, ELEVATION_NOTICE, ELEVATION_SETTING, elevationView, keptToast, refreshElevation } from './elevation';
import type { ElevationStatus } from './elevation';

const status = (patch: Partial<ElevationStatus>): ElevationStatus => ({ elevated: false, available: true, task: 'missing', ...patch });
const agent = { task: 'ours', protection: 'current', pin: 'ok', agent_capable: true, agent_protocol: 1, source_verified: true, task_enabled: true, agent_connected: false } as const;

afterEach(() => vi.unstubAllGlobals());

describe('兼容管理员权限窗口', () => {
  it('the notice is the agreed sentence and names the setting', () => {
    expect(ELEVATION_NOTICE).toBe('该窗口以管理员权限运行，系统拦截了点声的模拟点击/输入。可在 设置 → 通用 → 兼容管理员权限窗口 开启');
    expect(ELEVATION_SETTING).toBe('设置 → 通用 → 兼容管理员权限窗口');
  });

  it('shows core support independently of the UI token and keeps the task switch', () => {
    expect(elevationView(status({}), null)).toMatchObject({ on: false, enabled: true, badge: '普通模式', reconnect: false });
    for (const elevated of [false, true]) {
      expect(elevationView(status({ ...agent, elevated, agent_connected: true }), null)).toMatchObject({ on: true, enabled: true, tone: 'ok', badge: '已加固 · 管理员核心运行中', reconnect: false, refresh: '' });
    }
    expect(elevationView(status({ elevated: true }), null)).toMatchObject({ on: false, badge: '普通模式' });
    const other = elevationView(status({ task: 'other', task_path: String.raw`D:\Portable\DotVoice.exe` }), null);
    expect(other).toMatchObject({ on: false, enabled: true });
    expect(other.note).toContain(String.raw`D:\Portable\DotVoice.exe`);
  });

  it('a standard account, self-check and unanswered shell cannot switch', () => {
    expect(elevationView(status({ available: false }), null)).toMatchObject({ on: false, enabled: false, note: '当前 Windows 账户不是管理员，无法开启。' });
    expect(elevationView(status({ available: false, smoke: true }), null)).toMatchObject({ enabled: false, badge: '自检模式' });
    expect(elevationView(null, { general: { run_elevated: true } } as any)).toMatchObject({ on: true, enabled: false, tone: 'wait' });
  });

  it('retries a failed core connection without restarting the UI', () => {
    const view = elevationView(status({ ...agent, agent_error: '管理员核心启动失败，点声已使用普通模式。' }), null);
    expect(view).toMatchObject({ on: true, tone: 'bad', badge: '管理员核心未连接', reconnect: true, refresh: '重新加固' });
    expect(view.note).toBe('管理员核心启动失败，点声已使用普通模式。');
    expect(elevationView(status({ ...agent, source_verified: false }), null)).toMatchObject({ reconnect: false, refresh: '' });
    expect(elevationView(status({ ...agent, available: false }), null)).toMatchObject({ reconnect: false, refresh: '' });
    expect(elevationView(status({ ...agent, task_enabled: false }), null)).toMatchObject({ reconnect: false, note: '管理员启动任务已停用，请关闭后重新开启。点声已使用普通模式。' });
  });

  it('keeps a version mismatch in ordinary mode and offers hardening', () => {
    const view = elevationView(status({ ...agent, agent_error: '管理员组件版本不一致，点声已使用普通模式，请重新加固。' }), null);
    expect(view).toMatchObject({ tone: 'bad', badge: '管理员组件版本不一致', reconnect: false, refresh: '重新加固' });
    expect(view.note).toContain('普通模式');
  });

  it('offers a verified newer component', () => {
    const stale = status({ ...agent, protection: 'stale', source_version: '0.14.5', refresh_available: true });
    expect(elevationView(stale, null).refresh).toBe('更新至 0.14.5');
    expect(elevationView({ ...stale, agent_connected: true }, null)).toMatchObject({ badge: '已加固 · 管理员核心运行中', refresh: '更新至 0.14.5' });
    expect(elevationView({ ...stale, source_verified: false }, null).refresh).toBe('');
    expect(elevationView({ ...stale, refresh_available: false }, null).refresh).toBe('重新加固');
  });

  it('never attempts a connection to legacy components or infers support from their UI marker', () => {
    for (const patch of [
      { protection: 'legacy', agent_capable: false, agent_protocol: null },
      { protection: 'current', agent_capable: undefined, agent_protocol: undefined },
      { protection: 'failed', legacy_ui_failure: true, agent_capable: false },
      { protection: 'current', agent_protocol: 2 },
    ] as const) {
      const old = status({ ...agent, ...patch, protected_version: '0.14.3', source_version: '0.14.4' });
      expect(elevationView(old, null)).toMatchObject({ on: true, tone: 'bad', badge: '管理员组件需要更新', reconnect: false, refresh: '更新至 0.14.4' });
      expect(elevationView({ ...old, source_version: null }, null).refresh).toBe('更新管理员组件');
      expect(elevationView({ ...old, source_verified: false }, null).refresh).toBe('');
      const declined = elevationView({ ...old, refresh_declined: true }, null);
      expect(declined.note).toContain('普通模式');
      expect(declined.note).toContain('不会重复提醒');
      expect(declined.note).not.toContain('仍可安全使用');
    }
    expect(elevationView(status({ ...agent, legacy_ui_failure: true, agent_connected: true }), null)).toMatchObject({ tone: 'ok', badge: '已加固 · 管理员核心运行中' });
  });

  it('never offers to connect an unpinned copy but can reharden a verified source', () => {
    for (const patch of [
      { protection: 'mismatch', pin: 'mismatch' },
      { protection: 'current', pin: 'mismatch' },
      { protection: 'current', pin: 'missing' },
      { protection: 'missing', pin: 'missing' },
    ] as const) {
      const view = elevationView(status({ ...agent, ...patch }), null);
      expect(view).toMatchObject({ on: true, tone: 'bad', reconnect: false, refresh: '重新加固' });
      expect(view.badge).toMatch(/校验失败|缺失/);
    }
  });

  it('refreshes through the shell command without creating system effects in tests', async () => {
    const invoke = vi.fn().mockResolvedValue({ restarting: false });
    vi.stubGlobal('window', { __TAURI_INTERNALS__: { invoke } });
    await expect(refreshElevation()).resolves.toEqual({ restarting: false });
    expect(invoke.mock.calls[0]?.[0]).toBe('elevation_refresh');
    expect(invoke).toHaveBeenCalledTimes(1);
    invoke.mockRejectedValue('未更新，点声已使用普通模式。');
    await expect(refreshElevation()).rejects.toBe('未更新，点声已使用普通模式。');
  });

  it('never invokes native refresh from a browser preview', async () => {
    vi.stubGlobal('window', {});
    await expect(refreshElevation()).rejects.toThrow('界面预览不更改管理员副本。');
  });

  it('capsule and toast copy for dropped input', () => {
    expect(blockedChip('elevated')).toEqual({ title: '该窗口以管理员权限运行', hint: '系统拦截了点声的模拟点击/输入', detail: `可在 ${ELEVATION_SETTING} 开启` });
    expect(blockedChip('kept', true).hint).toBe('已复制到剪贴板，按 Ctrl+V 粘贴');
    expect(blockedChip('kept', false).hint).toContain('主窗口');
    expect(blockedChip('kept', true, 'elevated')).toEqual(blockedChip('kept', true));
    // A lock screen / UAC prompt refused the keystrokes: never blame an administrator window.
    const refused = blockedChip('kept', true, 'refused');
    expect(refused.title).toBe('文字没能输入');
    expect(refused.hint).toBe('已复制到剪贴板，按 Ctrl+V 粘贴');
    expect(refused.detail).not.toContain(ELEVATION_SETTING);
    // Some of it went in (refused midway, or the user switched windows): pasting it all would repeat the start.
    for (const reason of ['partial', 'switched']) {
      const partly = blockedChip('kept', true, reason);
      expect(partly.title).toBe('只输入了一部分');
      expect(partly.hint).toContain('先删掉已输入的部分');
      expect(partly.detail).not.toContain(ELEVATION_SETTING);
    }
    // Another window in front by the time the text came: kept, never typed there.
    const moved = blockedChip('kept', true, 'moved');
    expect(moved).toEqual({ title: '文字没有输入', hint: '已复制到剪贴板，按 Ctrl+V 粘贴', detail: '原来的窗口已经切走' });
    // A recognition that broke off types nothing, and says that what was heard is kept.
    expect(blockedChip('kept', true, 'interrupted')).toMatchObject({ title: '识别中断，没有输入', hint: '已识别的部分已复制，按 Ctrl+V 粘贴' });
    // DotVoice's own window was in front: nothing is typed into it, and the chip says why.
    expect(blockedChip('kept', true, 'own')).toEqual({ title: '文字没有输入', hint: '已复制到剪贴板，按 Ctrl+V 粘贴', detail: '最前面是点声自己的窗口' });
    for (const reason of ['moved', 'interrupted', 'partial', 'switched', 'refused', 'own']) expect(blockedChip('kept', false, reason).hint).toContain('主窗口');
    expect(keptToast({ not_typed_message: '核心的原话' })).toBe('核心的原话');
    expect(keptToast({ copied: true })).toContain('已复制到剪贴板');
    expect(keptToast({ copied: false })).toContain(ELEVATION_SETTING);
  });
});
