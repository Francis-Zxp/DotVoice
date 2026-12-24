/* 兼容管理员权限窗口: the ordinary UI connects to a protected administrator core. */
import { invoke } from '@tauri-apps/api/core';
import type { ElevationStatus as ShellElevationStatus, Prefs } from './types';

export type ElevationStatus = ShellElevationStatus & {
  protection?: 'current' | 'stale' | 'legacy' | 'mismatch' | 'missing' | 'none' | 'failed';
  /** Compatibility context from a previous administrator UI; never current health. */
  legacy_ui_failure?: boolean;
  agent_protocol?: number | null;
  agent_capable?: boolean;
  task_enabled?: boolean;
  protected_version?: string | null;
  source_version?: string | null;
  pin?: 'ok' | 'mismatch' | 'missing';
  source_verified?: boolean;
  refresh_available?: boolean;
  refresh_declined?: boolean;
  offer_pending?: boolean;
};

export async function refreshElevation(): Promise<{ restarting: boolean; warning?: string }> {
  if (typeof window === 'undefined' || !('__TAURI_INTERNALS__' in window)) throw new Error('界面预览不更改管理员副本。');
  return invoke('elevation_refresh');
}

export const ELEVATION_SETTING = '设置 → 通用 → 兼容管理员权限窗口';
export const ELEVATION_NOTICE = `该窗口以管理员权限运行，系统拦截了点声的模拟点击/输入。可在 ${ELEVATION_SETTING} 开启`;

export interface ElevationView {
  /** The switch: on while the logon task exists for this DotVoice. */
  on: boolean;
  /** The switch can be used (an administrator account, not the UI self-check). */
  enabled: boolean;
  tone: 'ok' | 'off' | 'bad' | 'wait';
  /** Short state next to the title. */
  badge: string;
  /** Anything that needs saying beyond the description ('' = nothing). */
  note: string;
  /** Retry the administrator core connection without restarting the UI. */
  reconnect: boolean;
  /** Manual hardening / refresh label; empty when the source cannot be used safely. */
  refresh: string;
}

/** What the settings row shows. `status` null: the shell has not answered (yet). */
export function elevationView(status: ElevationStatus | null, prefs: Prefs | null): ElevationView {
  if (!status) {
    const on = !!prefs?.general?.run_elevated;
    return { on, enabled: false, tone: 'wait', badge: '正在检查', note: '', reconnect: false, refresh: '' };
  }
  const on = status.task === 'ours';
  if (status.smoke) return { on, enabled: false, tone: 'off', badge: '自检模式', note: '界面自检模式不更改管理员设置。', reconnect: false, refresh: '' };
  const enabled = status.available || status.elevated;
  const canUpdate = enabled && !!status.source_verified;
  if (on && (status.protection === 'mismatch' || status.protection === 'missing'
    || ((status.protection === 'current' || status.protection === 'stale') && status.pin !== 'ok'))) {
    return {
      on, enabled, tone: 'bad', badge: status.protection === 'missing' ? '管理员组件缺失' : '管理员组件校验失败',
      note: '点声已使用普通模式。请重新加固管理员组件。', reconnect: false, refresh: canUpdate ? '重新加固' : '',
    };
  }
  if (on && (status.protection === 'legacy' || status.protection === 'failed' || !status.agent_capable || status.agent_protocol !== 1)) {
    return {
      on, enabled, tone: 'bad', badge: '管理员组件需要更新',
      note: status.refresh_declined
        ? '已暂不更新，点声使用普通模式；下次启动不会重复提醒。'
        : '更新管理员组件后可用于管理员窗口，需要确认一次 Windows 管理员提示。',
      reconnect: false, refresh: canUpdate ? status.source_version ? `更新至 ${status.source_version}` : '更新管理员组件' : '',
    };
  }
  if (on) {
    const stale = status.protection === 'stale';
    const refresh = canUpdate ? stale && status.refresh_available && status.source_version ? `更新至 ${status.source_version}` : '重新加固' : '';
    if (status.agent_connected) {
      return {
        on, enabled, tone: stale ? 'bad' : 'ok', badge: '已加固 · 管理员核心运行中',
        note: stale ? `管理员组件可更新${status.source_version ? `至 ${status.source_version}` : ''}，需要确认一次 Windows 管理员提示。` : '',
        reconnect: false, refresh: stale ? refresh : '',
      };
    }
    const mismatch = !!status.agent_error?.includes('版本不一致');
    return {
      on, enabled, tone: 'bad', badge: mismatch ? '管理员组件版本不一致' : '管理员核心未连接',
      note: status.agent_error || (status.task_enabled === false ? '管理员启动任务已停用，请关闭后重新开启。点声已使用普通模式。' : '点声已使用普通模式，可重试连接管理员核心。'),
      reconnect: canUpdate && !mismatch && status.task_enabled !== false, refresh,
    };
  }
  if (!enabled) {
    return { on: false, enabled: false, tone: 'off', badge: '普通模式', note: '当前 Windows 账户不是管理员，无法开启。', reconnect: false, refresh: '' };
  }
  if (status.task === 'other') {
    return {
      on: false, enabled: true, tone: 'off', badge: '普通模式',
      note: `计划任务指向另一份点声${status.task_path ? `（${status.task_path}）` : ''}；开启会改为这一份。`, reconnect: false, refresh: '',
    };
  }
  return { on, enabled: true, tone: 'off', badge: '普通模式', note: '', reconnect: false, refresh: '' };
}

/** The capsule chip after an administrator window dropped DotVoice's input. */
export interface BlockedChip { title: string; hint: string; detail: string }

export function blockedChip(kind: 'elevated' | 'kept', copied = false, reason: string = 'elevated'): BlockedChip {
  if (kind === 'kept' && reason === 'moved') {
    // Another window is in front now: never typed into that one.
    return {
      title: '文字没有输入',
      hint: copied ? '已复制到剪贴板，按 Ctrl+V 粘贴' : '文字保留在点声主窗口的本次结果里',
      detail: '原来的窗口已经切走',
    };
  }
  if (kind === 'kept' && reason === 'own') {
    // DotVoice's own window was in front: nothing is ever typed into it.
    return {
      title: '文字没有输入',
      hint: copied ? '已复制到剪贴板，按 Ctrl+V 粘贴' : '文字保留在点声主窗口的本次结果里',
      detail: '最前面是点声自己的窗口',
    };
  }
  if (kind === 'kept' && reason === 'interrupted') {
    return {
      title: '识别中断，没有输入',
      hint: copied ? '已识别的部分已复制，按 Ctrl+V 粘贴' : '已识别的部分在点声主窗口的本次结果里',
      detail: '不完整的文字不会直接输入',
    };
  }
  if (kind === 'kept' && (reason === 'switched' || reason === 'partial')) {
    // The start is in already: pasting the whole text as it is would repeat it.
    return {
      title: '只输入了一部分',
      hint: copied ? '全文已复制：先删掉已输入的部分，再粘贴' : '全文保留在点声主窗口的本次结果里',
      detail: reason === 'switched' ? '输入到一半时切换了窗口' : '系统中途拒绝了模拟输入（可能是锁屏或 UAC 提示）',
    };
  }
  if (kind === 'kept' && reason !== 'elevated') {
    // Windows refused the keystrokes (DotVoice may itself be elevated): no administrator window.
    return {
      title: '文字没能输入',
      hint: copied ? '已复制到剪贴板，按 Ctrl+V 粘贴' : '文字保留在点声主窗口的本次结果里',
      detail: '系统拒绝了模拟输入（可能是锁屏或 UAC 提示）',
    };
  }
  if (kind === 'kept') {
    return {
      title: '文字没能输入到管理员窗口',
      hint: copied ? '已复制到剪贴板，按 Ctrl+V 粘贴' : '文字保留在点声主窗口的本次结果里',
      detail: `可在 ${ELEVATION_SETTING} 开启`,
    };
  }
  return { title: '该窗口以管理员权限运行', hint: '系统拦截了点声的模拟点击/输入', detail: `可在 ${ELEVATION_SETTING} 开启` };
}

/** The main window's toast for a result an administrator window refused (the core's
    sentence when it sent one). */
export function keptToast(result: { copied?: boolean; not_typed_message?: string }): string {
  if (result.not_typed_message) return result.not_typed_message;
  return `文字没能输入：该窗口以管理员权限运行，系统拦截了点声的模拟输入。${result.copied ? '文字已复制到剪贴板，按 Ctrl+V 粘贴' : '文字保留在本次结果里'}；在 ${ELEVATION_SETTING} 开启后可直接输入。`;
}
