import { AnimatePresence, motion } from 'motion/react';
import {
  AlertTriangle, AppWindow, AudioLines, AudioWaveform, Bell, Bug, CircleDot, Command, Flashlight, FolderOpen, Hand, Keyboard, MousePointer2, MousePointerClick, Palette, Play,
  Power, Printer, Radar, RotateCcw, ShieldAlert, ShieldCheck, Wand2, Wind, X, Zap, ZoomIn,
} from 'lucide-react';
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { StatusDot } from '../components/EngineParts';
import { AppUpdateCard } from '../components/AppUpdate';
import { Glass, InfoTip, LensThumb, LiquidSurface, PageHeader, Range, Segmented, SettingRow, spring, Switch, useModalFocus, useReducedMotion } from '../components/ui';
import { LENS } from '../lib/liquidGlass';
import { call, onCore, shell } from '../lib/bridge';
import { baseusPresent } from '../lib/devices';
import { accelerator, sameAccelerator } from '../lib/hotkey';
import { elevationView, refreshElevation, type ElevationStatus } from '../lib/elevation';
import { bindingDetail, extraCodes, slotLabel } from '../lib/format';
import { act, useStore } from '../lib/store';
import type { Bindings, OverlayAnchor, OverlayMonitor, Prefs, ProbeEvent, Tool, WhisperMode } from '../lib/types';
import { EngineSection } from './EngineSection';
import { ANCHORS } from '../overlay/layout';

type DeviceTab = 'baseus' | 'pv60' | 'tidepool';
type SetPrefs = (patch: Record<string, unknown>) => Promise<void>;

function usePrefs() {
  const prefs = useStore((s) => s.prefs);
  const set = async (patch: Partial<Record<keyof Prefs, unknown>>) => {
    const data = await act<Prefs>('prefs_set', { patch });
    if (data) useStore.setState({ prefs: data });
  };
  return [prefs, set] as const;
}

/* Six groups, one on screen at a time: each is a short page instead of one long scroll. The
   sections keep their own ids (set-…) for links and tests. */
const SECTION_TITLE = {
  engine: '语音引擎', voice: '语音识别', devices: '多设备', keys: '笔的按键', hotkeys: '键盘快捷键',
  airmouse: '飞鼠', present: '演示', feedback: '声音与胶囊', appearance: '外观', general: '通用',
} as const;
type SectionId = keyof typeof SECTION_TITLE;

const GROUPS = [
  { id: 'voice', label: '语音', icon: AudioWaveform },
  { id: 'pen', label: '笔与按键', icon: Keyboard },
  { id: 'mouse', label: '飞鼠与演示', icon: MousePointerClick },
  { id: 'feedback', label: '声音与胶囊', icon: Bell },
  { id: 'appearance', label: '外观', icon: Palette },
  { id: 'general', label: '通用', icon: ShieldCheck },
] as const;
export type SettingsGroup = typeof GROUPS[number]['id'];

let nextGroup: SettingsGroup | null = null;
/** Another page opens 设置 at a group (设备 → 按键设置): call before switching to the page. */
export function openSettingsGroup(group: SettingsGroup) { nextGroup = group; }

function GroupTabs({ active, onChange, reduced }: { active: SettingsGroup; onChange: (group: SettingsGroup) => void; reduced: boolean }) {
  const bar = useRef<HTMLDivElement>(null);
  return (
    <LiquidSurface ref={bar} lens={LENS.bar} className="section-bar floating" role="tablist" aria-label="设置分类">
      {GROUPS.map(({ id, label, icon: Icon }) => (
        <button key={id} role="tab" aria-selected={active === id} aria-current={active === id} onClick={() => active !== id && onChange(id)}>
          {active === id && <motion.span layoutId="section-thumb" className="liquid legacy-thumb absolute inset-0 rounded-full" transition={spring.snappy} />}
          <Icon size={14} />
          <span>{label}</span>
        </button>
      ))}
      <LensThumb host={bar} index={GROUPS.findIndex((g) => g.id === active)} lens={LENS.thumb} reduced={reduced} />
    </LiquidSurface>
  );
}

function Section({ id, hint, action, children }: { id: SectionId; hint?: string; action?: ReactNode; children: ReactNode }) {
  const title = SECTION_TITLE[id];
  return (
    <section id={`set-${id}`} className="settings-section" aria-label={title}>
      <div className="section-title">
        <h2>{title}</h2>
        {hint && <span className="section-hint">{hint}</span>}
        {action && <span className="ml-auto flex shrink-0 items-center gap-2">{action}</span>}
      </div>
      <div className="grid gap-4">{children}</div>
    </section>
  );
}

export function SettingsPage() {
  const [prefs, setPrefs] = usePrefs();
  const engine = useStore((s) => s.engine);
  const openWizard = useStore((s) => s.openWizard);
  // The in-app switch or the Windows setting (B36): the tab thumb glides only with motion on.
  const reduced = useReducedMotion();
  const [group, setGroup] = useState<SettingsGroup>(() => {
    const first = nextGroup ?? 'voice';
    nextGroup = null;
    return first;
  });
  function choose(next: SettingsGroup) {
    setGroup(next);
    document.getElementById('main')?.scrollTo({ top: 0 });
  }
  if (!prefs) return null;
  const set = setPrefs as SetPrefs;
  return (
    <div className="pb-10">
      <PageHeader title="设置" />
      <GroupTabs active={group} onChange={choose} reduced={reduced} />
      <SettingsWarnings />
      <AnimatePresence mode="wait" initial={false}>
        <motion.div key={group} className="grid gap-8" role="tabpanel" aria-label={GROUPS.find((g) => g.id === group)?.label}
          initial={reduced ? { opacity: 0 } : { opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, transition: { duration: .08 } }}
          transition={reduced ? { duration: .12 } : spring.soft}>
          {group === 'voice' && <>
            <Section id="engine" hint={`当前：${engine.label}`}
              action={<button className="btn btn-ghost btn-sm" onClick={openWizard}><Wand2 size={14} />重新运行配置向导</button>}>
              <EngineSection prefs={prefs} />
            </Section>
            <Section id="voice">
              <Glass className="px-6 py-1">
                <SettingRow icon={<AudioLines size={16} />} title="实时文字" description="豆包和百炼支持边说边显示"
                  detail="OpenLess 是否显示实时文字取决于它的远程输入支持；没有实时文字时显示声线，说完后显示定稿。" />
                <WhisperRow prefs={prefs} setPrefs={set} />
                <DiagnosticsRow prefs={prefs} setPrefs={set} />
              </Glass>
            </Section>
          </>}
          {group === 'pen' && <>
            <Section id="devices">
              <Glass className="px-6 py-1">
                <SettingRow icon={<Hand size={16} />} title="随拿随用" description="BS-OH085、PV60 与 Tidepool 同时待命，拿起哪个用哪个"
                  detail="关闭后只用当前选择的设备。">
                  <Switch label="随拿随用" checked={prefs.devices?.coexist ?? true} onChange={(v) => set({ devices: { coexist: v } })} />
                </SettingRow>
                <SettingRow icon={<Printer size={16} />} title="拦截笔的放映快捷键" description="只在 PowerPoint / WPS 放映时放行"
                  detail={<>笔的部分按键会同时发出 PowerPoint 放映快捷键，例如 ⑧ 会发 <span className="kbd">Ctrl</span>+<span className="kbd">P</span>，在普通窗口里会弹出“打印”；长按 ④ 会发 <span className="kbd">B</span>（黑屏），会在编辑框里打出一个 b。开启后只在放映时放行；演示模式下长按 ④ 照常黑屏。</>}>
                  <Switch label="拦截笔的放映快捷键" checked={prefs.pen?.guard_shortcuts ?? true} onChange={(v) => set({ pen: { guard_shortcuts: v } })} />
                </SettingRow>
              </Glass>
            </Section>
            <Section id="keys" hint="每支笔的按键不同，分别设置">
              <BindingsCard />
            </Section>
            <Section id="hotkeys" hint="不用笔时，从键盘控制">
              <HotkeysCard prefs={prefs} setPrefs={set} />
            </Section>
          </>}
          {group === 'mouse' && <>
            <Section id="airmouse" hint="单击 ⑤ 就是左键；③④ 短按始终翻页">
              <AirMouseCard prefs={prefs} setPrefs={set} />
            </Section>
            <Section id="present" hint="任何窗口都能用的激光、聚光灯与放大镜">
              <PresentCard />
            </Section>
          </>}
          {group === 'feedback' && (
            <Section id="feedback" hint="不看屏幕也知道当前状态">
              <div className="grid gap-4" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(310px, 1fr))' }}>
                <SoundsCard prefs={prefs} setPrefs={set} />
                <CapsuleCard prefs={prefs} setPrefs={set} />
              </div>
            </Section>
          )}
          {group === 'appearance' && (
            <Section id="appearance">
              <Glass className="px-6 py-1">
                <SettingRow icon={<Palette size={16} />} title="主题" description="液态玻璃会轻微透出窗口后方，控件带折射"
                  detail="关闭 Windows 的透明效果时，液态玻璃改用实色底。" />
                <ThemePicker value={prefs.appearance.theme} onChange={(theme) => set({ appearance: { theme } })} />
                <SettingRow icon={<CircleDot size={16} />} title="桌面图标实时状态点" description="绿点就绪，灰点暂停，红点出错"
                  detail="桌面、开始菜单和任务栏上的点声图标像托盘一样显示状态。">
                  <Switch label="桌面图标实时状态点" checked={prefs.appearance.live_shortcut ?? true} onChange={(v) => set({ appearance: { live_shortcut: v } })} />
                </SettingRow>
                <SettingRow icon={<Wind size={16} />} title="减少动态效果" description="保留状态提示，停止变形和流动动画">
                  <Switch label="减少动态效果" checked={prefs.appearance.reduced_motion} onChange={(v) => set({ appearance: { reduced_motion: v } })} />
                </SettingRow>
              </Glass>
            </Section>
          )}
          {group === 'general' && (
            <Section id="general">
              <AppUpdateCard />
              <Glass className="px-6 py-1">
                <SettingRow icon={<Wand2 size={16} />} title="配置向导" description="重新检查接收器和麦克风、选择语音引擎、试说一句">
                  <button className="btn btn-sm" onClick={openWizard}>重新运行</button>
                </SettingRow>
                <SettingRow icon={<AppWindow size={16} />} title="关闭后留在后台" description="双击托盘图标返回，右键可退出"
                  detail="关闭窗口后语音输入保持当前状态。" />
                {/* prefs general.restore_armed (core): absent in an older core = on. */}
                <SettingRow icon={<Power size={16} />} title="启动时恢复上次的语音启用状态" description="关闭后，每次启动需要手动点「启用语音」">
                  <Switch label="启动时恢复上次的语音启用状态" checked={prefs.general?.restore_armed ?? true} onChange={(v) => set({ general: { restore_armed: v } })} />
                </SettingRow>
                <ElevationRow prefs={prefs} />
                <SettingRow icon={<ShieldCheck size={16} />} title="隐私" description="默认不保存录音；云服务密钥加密保存在本机"
                  detail="只有在“语音识别”里打开调试录音时，才在本机保留最近 3 段，24 小时后自动删除。普通输入不保存文字；笔记整段保存在本机。选豆包语音或阿里云百炼时，录音会实时发给对应的云服务识别；它们的密钥用 Windows 数据保护加密，只保存在这台电脑。电量、时长与次数只记录数字，每支笔分别统计。" />
              </Glass>
              <ProbeCard />
            </Section>
          )}
        </motion.div>
      </AnimatePresence>
    </div>
  );
}

const THEMES: { value: Prefs['appearance']['theme']; label: string }[] = [
  { value: 'system', label: '跟随系统' },
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
  { value: 'glass-light', label: '液态玻璃 · 浅' },
  { value: 'glass', label: '液态玻璃 · 深' },
];

/* The looks as small windows, the way an OS offers them: the difference is seen, not read. */
function ThemePicker({ value, onChange }: { value: Prefs['appearance']['theme']; onChange: (theme: Prefs['appearance']['theme']) => void }) {
  return (
    <div className="theme-picker" role="radiogroup" aria-label="主题">
      {THEMES.map((theme) => (
        <button key={theme.value} role="radio" aria-checked={value === theme.value} className="theme-option"
          onClick={() => value !== theme.value && onChange(theme.value)}>
          <span className={`theme-swatch is-${theme.value}`} aria-hidden="true"><i /><b /></span>
          <span className="theme-label">{theme.label}</span>
        </button>
      ))}
    </div>
  );
}

/* 兼容管理员权限窗口 (prefs general.run_elevated, mirrored by the shell). Windows drops
   simulated clicks and typing aimed at an administrator window (UIPI). The ordinary UI
   connects to a protected administrator core, refreshed with one UAC. */
function ElevationRow({ prefs }: { prefs: Prefs }) {
  const notify = useStore((s) => s.notify);
  const busy = useStore((s) => ['starting', 'recording', 'processing'].includes(s.state.phase));
  const [status, setStatus] = useState<ElevationStatus | null>(null);
  const [working, setWorking] = useState(false);
  const refresh = useCallback(() => {
    shell.elevationStatus().then((value) => setStatus(value ?? null)).catch(() => setStatus(null));
  }, []);
  useEffect(refresh, [refresh]);
  useEffect(() => onCore((event) => {
    if (event === 'ready' || event === 'core_exit' || event === 'fatal') refresh();
  }), [refresh]);
  const view = elevationView(status, prefs);
  async function toggle(enabled: boolean) {
    if (busy) { notify('正在录音或识别，请等本段结束后再切换', 'error'); return; }
    setWorking(true);
    try {
      const answer = await shell.elevationSet(enabled);
      if (answer?.warning) notify(answer.warning, 'error');
      else notify(enabled ? '已开启，管理员核心已连接' : '已关闭，点声已使用普通核心', 'success');
    } catch (error) {
      notify(String((error as Error)?.message ?? error) || '没有完成，设置未更改', 'error');
    } finally {
      setWorking(false);
      refresh();
    }
  }
  async function reconnect() {
    if (busy) { notify('正在录音或识别，请等本段结束后再连接', 'error'); return; }
    setWorking(true);
    try {
      const answer = await shell.elevationRestart();
      if (answer?.warning) notify(answer.warning, 'error');
      else notify(answer?.connected === false ? '管理员核心未连接，点声已使用普通模式' : '管理员核心已连接', answer?.connected === false ? 'error' : 'success');
    } catch (error) {
      notify(String((error as Error)?.message ?? error), 'error');
    } finally {
      setWorking(false);
      refresh();
    }
  }
  async function updateCopy() {
    if (busy) { notify('正在录音或识别，请等本段结束后再更新', 'error'); return; }
    setWorking(true);
    try {
      const answer = await refreshElevation();
      if (answer.warning) notify(answer.warning, 'error');
      else notify('管理员组件已更新，管理员核心已连接', 'success');
    } catch (error) {
      notify(String((error as Error)?.message ?? error) || '未更新，现有设置保留', 'error');
    } finally {
      setWorking(false);
      refresh();
    }
  }
  return (
    <SettingRow icon={<ShieldAlert size={16} />} title="兼容管理员权限窗口" badge={<StatusDot tone={view.tone}>{view.badge}</StatusDot>}
      description={<>向管理员权限窗口模拟点击、滚动和文字输入{view.note && <span className="block pt-1" data-elevation-note>{view.note}</span>}</>}
      detail="确认一次 Windows 管理员提示后，会在 Program Files 创建并校验管理员组件，登录 Windows 时启动管理员核心；界面使用普通权限。更新组件需再次确认。关闭时删除管理员任务和组件，并使用普通核心。">
      {view.refresh && <button className="btn btn-sm" disabled={working} onClick={updateCopy}>{view.refresh}</button>}
      {view.reconnect && <button className="btn btn-sm" disabled={working} onClick={reconnect}>重试连接</button>}
      <Switch label="兼容管理员权限窗口" checked={view.on} disabled={!view.enabled || working} onChange={toggle} />
    </SettingRow>
  );
}

function WhisperRow({ prefs, setPrefs }: { prefs: Prefs; setPrefs: SetPrefs }) {
  const value: WhisperMode = prefs.voice?.whisper ?? 'auto';
  const line = { auto: '检测到轻声时自动启用', on: '每一段都按轻声处理，适合深夜、图书馆、会议旁听', off: '按正常音量识别' }[value];
  return (
    <SettingRow icon={<Wind size={16} />} title="气声识别" description={line}
      detail="轻声、气声说话也能识别：提高收音增益、放宽静音判定，不再被当成“没听到”。">
      <Segmented label="气声识别" value={value} onChange={(whisper) => setPrefs({ voice: { whisper } })}
        options={[{ value: 'auto', label: '自动' }, { value: 'on', label: '始终' }, { value: 'off', label: '关闭' }]} />
    </SettingRow>
  );
}

/* Opt-in debug recordings (prefs diagnostics.save_audio, bridge.diagnostics): the raw and the
   sent audio of the last 3 recordings plus the 气声 front end's numbers, for tuning soft
   speech with real data. Local files only; the core deletes them after 24 hours. */
/* Settings files the core could not read as they were: said here, not only in a log
   (prefs.json unreadable: defaults or the saved copy are in use; a key binding reset). */
function SettingsWarnings() {
  const prefsWarning = useStore((s) => s.prefsWarning);
  const bindingsWarning = useStore((s) => s.bindings?.warning ?? '');
  const items = [prefsWarning, bindingsWarning].filter(Boolean);
  if (!items.length) return null;
  return (
    <div className="mb-6 grid gap-2" data-settings-warnings>
      {items.map((text) => (
        <div key={text} className="banner" role="status">
          <span className="banner-ico" data-tone="bad"><AlertTriangle size={15} /></span>
          <span className="flex-1">{text}</span>
        </div>
      ))}
    </div>
  );
}

function DiagnosticsRow({ prefs, setPrefs }: { prefs: Prefs; setPrefs: SetPrefs }) {
  const on = prefs.diagnostics?.save_audio ?? false;
  return (
    <SettingRow icon={<Bug size={16} />} title="保存最近 3 段录音用于调试" description="仅本机，24 小时后自动删除"
      detail="每段保存两份录音：笔的麦克风原始声音，和经过气声处理后发给语音引擎的声音，另附处理参数和识别结果，用来调整轻声识别。只在这台电脑上，不会上传。默认关闭；关闭时已保存的录音会立即删除。">
      {on && <button className="btn btn-ghost btn-sm" onClick={() => act('open_diagnostics')}><FolderOpen size={14} />打开文件夹</button>}
      <Switch label="保存最近 3 段录音用于调试" checked={on} onChange={(save_audio) => setPrefs({ diagnostics: { save_audio } })} />
    </SettingRow>
  );
}

function BindingsCard() {
  const bindings = useStore((s) => s.bindings);
  const [tab, setTab] = useState<DeviceTab>('baseus');
  const [learning, setLearning] = useLearning();
  const slots = ['toggle_mode', 'quick_note', 'arm_toggle', 'cancel'];
  const current = bindings?.devices?.[tab] ?? {};
  // From the live bindings: a cleared slot is not described as if it still worked.
  const guide = [current.toggle_mode?.label && `${current.toggle_mode.label} 循环切换模式`, current.quick_note?.label && `${current.quick_note.label} 记闪念笔记`]
    .filter(Boolean).join('，');

  async function reset(slot?: string) {
    const data = await act<Bindings>('binding_reset', { device: tab, slot: slot ?? null });
    if (data) useStore.setState({ bindings: data });
  }
  async function clear(slot: string) {
    const data = await act<Bindings>('binding_set', { device: tab, slot, binding: null });
    if (data) useStore.setState({ bindings: data });
  }
  async function learn(slot: string) {
    useStore.setState({ learn: null });
    if (await act('binding_learn', { device: tab, slot })) setLearning({ device: tab, slot });
  }

  return (
    <Glass className="px-6 py-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="title-sm">按键与模式切换</div>
          <p className="muted mt-0.5 text-[12.5px]">录音键属于语音协议，不能改作其它用途。</p>
        </div>
        <Segmented label="设备" value={tab} onChange={setTab}
          options={[{ value: 'baseus', label: 'BS-OH085' }, { value: 'pv60', label: 'PV60' }, { value: 'tidepool', label: 'Tidepool' }]} />
      </div>
      <AnimatePresence mode="wait" initial={false}>
        <motion.div key={tab} initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -4, transition: { duration: .1 } }} transition={spring.soft}>
          {tab === 'tidepool' ? (
            <p className="glass-flat mt-4 px-4 py-3 text-[13px]">Tidepool 的按键由它自己的接收器处理。请在“快捷键”中设置切换键；它的录音由自己的接收器交给 OpenLess，暂不能记为点声笔记。</p>
          ) : (
            <div className="well mt-4">
              {slots.map((slot) => {
                const binding = current[slot];
                return (
                  <div key={slot} className="binding-row grid items-center gap-4 px-4 py-2.5" style={{ gridTemplateColumns: 'minmax(96px,150px) minmax(0,1fr) auto' }}>
                    <div className="text-[13px] font-semibold">{slotLabel[slot]}</div>
                    <div className="min-w-0 truncate text-[13px]">
                      {binding ? (
                        <>
                          <span className="font-semibold">{binding.label || '自定义'}</span>
                          <span className="faint ml-2">{[extraCodes(binding), binding.ignore?.length ? `松开 ${binding.ignore.join('/').toUpperCase()} 忽略` : ''].filter(Boolean).join(' · ')}</span>
                          {binding.default && <span className="chip ml-2" style={{ height: 20, fontSize: 11 }}>默认</span>}
                        </>
                      ) : <span className="faint">未绑定</span>}
                    </div>
                    <div className="flex gap-1">
                      <button className="btn btn-sm" onClick={() => learn(slot)}>录制</button>
                      {/* A cleared slot that ships with a default can go back to it too. */}
                      {(binding ? !binding.default : !!bindings?.defaults?.[tab]?.includes(slot)) && <button className="btn btn-ghost btn-sm btn-icon" onClick={() => reset(slot)} title="恢复默认" aria-label="恢复默认"><RotateCcw size={14} /></button>}
                      {binding && <button className="btn btn-ghost btn-sm btn-icon" onClick={() => clear(slot)} title="解除绑定" aria-label="解除绑定"><X size={14} /></button>}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
          {tab === 'baseus' && guide && <p className="faint mt-3 flex items-center gap-1 text-[12px]">{guide}
            {current.toggle_mode?.default && current.quick_note?.default && <InfoTip label="⑦ 键" text="长按 ⑦ 在 输入 → 笔记 → 演示 之间循环。短按 ⑦ 记闪念笔记：第一下开始（笔的麦克风随之打开），第二下结束并保存到笔记，在任何模式下都不会输入到光标处，也不改变当前模式。已实测：⑦ 短按发 7A/7B，长按发 7C/7D。" />}</p>}
          {tab === 'pv60' && <p className="faint mt-3 text-[12px]">PV60 的额外按键要在“启用语音输入”后才能识别（需要专用 HID 握手）。</p>}
        </motion.div>
      </AnimatePresence>
      <LearnDialog open={learning} onClose={() => setLearning(null)} />
    </Glass>
  );
}

/** The key being recorded (for LearnDialog); none any more once the core has restarted. */
function useLearning() {
  const [learning, setLearning] = useState<{ device: string; slot: string } | null>(null);
  const starts = useStore((s) => s.coreStarts);
  useEffect(() => setLearning(null), [starts]);
  return [learning, setLearning] as const;
}

function LearnDialog({ open, onClose }: { open: { device: string; slot: string } | null; onClose: () => void }) {
  const learn = useStore((s) => s.learn);
  // A wheel key: one press of a pen key (the volume keys send their own codes); ⑤ may be held.
  const wheel = !!open && ['airmouse_wheel_up', 'airmouse_wheel_down'].includes(open.slot);
  const hold = !!open && ['airmouse_activity', 'airmouse_ctrl', 'annotate'].includes(open.slot);
  const long = !!open && open.slot === 'right_click';  // one long press; the short press stays native
  // PV60: one press is saved at once (keymap: only vendor keys take two taps); its release never fires.
  const single = open?.device === 'pv60';
  const status = learn?.status ?? 'waiting';
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    if (open && (status === 'done' || status === 'timeout' || status === 'cancelled')) {
      const timer = window.setTimeout(() => closeRef.current(), status === 'done' ? 900 : 1600);
      return () => clearTimeout(timer);
    }
  }, [open, status]);
  const recording = useRef(false);
  recording.current = !!open && status !== 'done';
  async function cancel() {
    if (recording.current) await act('binding_cancel');
    closeRef.current();
  }
  // Leaving the page during learning must release the next ordinary pen press.
  useEffect(() => () => { if (recording.current) call('binding_cancel').catch(() => {}); }, []);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') cancel(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  async function skip() {
    const data = await act<Bindings>('binding_skip');
    if (data) useStore.setState({ bindings: data });
  }
  // The dialog owns the keyboard while it is open (B32): focus moves in, Tab stays inside, and
  // goes back to the 录制 button when it closes.
  const box = useRef<HTMLDivElement>(null);
  useModalFocus(box, !!open);
  const step = learn?.step ?? 'tap';
  return (
    <AnimatePresence>
      {open && (
        <motion.div className="dialog-scrim" onClick={(e) => e.target === e.currentTarget && cancel()}
          initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
          <motion.div ref={box} tabIndex={-1} role="dialog" aria-modal="true" aria-label="录制按键" className="floating lg-thick w-[440px] max-w-[calc(100vw-48px)] rounded-[24px] px-7 py-6 outline-none"
            initial={{ scale: .94, y: 14, opacity: 0 }} animate={{ scale: 1, y: 0, opacity: 1 }} exit={{ scale: .96, y: 6, opacity: 0 }} transition={spring.soft}>
            <div className="flex items-center gap-2">
              <span className={`listen-dot ${status === 'done' ? 'is-done' : ''}`} aria-hidden="true" />
              <div className="eyebrow">{slotLabel[open.slot]}</div>
            </div>
            <h2 className="title-lg mt-2 text-[22px]">
              {status === 'done' ? '已保存' : wheel ? '在笔上按一下这个键' : hold ? '按住这个键 1 秒再松开' : long ? '长按这个键约 1 秒再松开' : single ? '按一下这个键' : step === 'tap' ? '短按这个键两下' : '再长按 1 秒后松开'}
            </h2>
            <p className="muted mt-2 text-[13px] leading-relaxed">
              {wheel ? '可以先按住 ⑤ 再按（⑤ 本身不会被录下）。按住 ⑤ 时这个键是滚轮：按一下滚一段，按住持续滚动，演示模式用放大镜时调倍数；不按 ⑤ 时保持原功能。'
                : hold ? '记录“按下”和“松开”两种报文：按下开始，松开结束。'
                : long ? '只记录长按发出的键码，短按仍是原来的功能（翻页）。录好后，输入、笔记模式下长按就是右键。'
                : single ? '只记录这个键按下时的报文，按一下即可保存；这一下不会触发功能。'
                : step === 'tap' ? '两下是为了同时记住“开始 / 结束”两种报文，这样每按一次都会生效。'
                  : '长按的“按下”会触发，“松开”会被忽略，避免一次长按切换两次。'}
            </p>
            <div className="mt-4 flex min-h-[34px] flex-wrap items-center gap-2">
              {(learn?.captured ?? []).map((code, i) => (
                <motion.span key={i} initial={{ scale: .6, opacity: 0 }} animate={{ scale: 1, opacity: 1 }} transition={spring.snappy} className="chip num" style={{ height: 30, fontSize: 13 }}>{code}</motion.span>
              ))}
              {!(learn?.captured?.length) && <span className="faint text-[13px]">等待按键…</span>}
            </div>
            {learn?.message && <p className="mt-3 text-[13px]" style={{ color: status === 'error' ? 'var(--bad-text)' : 'var(--ok-text)' }}>{learn.message}</p>}
            <div className="mt-5 flex justify-end gap-2">
              {!wheel && !hold && !long && step === 'hold' && status !== 'done' && <button className="btn btn-sm" onClick={skip}>这个键没有长按，跳过</button>}
              <button className="btn btn-ghost btn-sm" onClick={cancel}>{status === 'done' ? '关闭' : '取消'}</button>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

/* `other`: the other global shortcut and its name. The same combination twice would leave one
   of them silently unregistered (B33): it is refused here, with the reason under the field. */
function HotkeyField({ value, onChange, label, other }: { value: string; onChange: (value: string) => void; label: string; other: { value: string; name: string } }) {
  const [recording, setRecording] = useState(false);
  const [clash, setClash] = useState('');
  return (
    <div className="flex flex-col items-end gap-1">
      <div className="flex items-center gap-1.5">
        <div className={`hotkey ${recording ? 'is-recording' : ''}`}>
          <input readOnly className="field num w-[180px] text-center" aria-label={label} aria-invalid={!!clash || undefined}
            value={recording ? '请按下组合键…' : value || '未设置'}
            onFocus={() => setRecording(true)} onBlur={() => setRecording(false)}
            onKeyDown={(e) => {
              // Tab / Shift+Tab move focus as usual (blur ends recording); never a shortcut.
              if (e.key === 'Tab' && !e.ctrlKey && !e.altKey && !e.metaKey) return;
              e.preventDefault();
              if (e.key === 'Escape') { setClash(''); (e.target as HTMLInputElement).blur(); return; }
              const accel = accelerator(e);
              if (!accel) return;
              if (sameAccelerator(accel, other.value)) { setClash(`${accel} 已用于“${other.name}”，请换一个组合`); return; }
              setClash('');
              onChange(accel);
              (e.target as HTMLInputElement).blur();
            }} />
        </div>
        <button className="btn btn-ghost btn-sm btn-icon" style={{ visibility: value ? 'visible' : 'hidden' }} onClick={() => { setClash(''); onChange(''); }} aria-label="清除快捷键" title="清除快捷键"><X size={14} /></button>
      </div>
      {clash && <span className="text-[12px]" role="alert" style={{ color: 'var(--bad-text)' }} data-hotkey-clash>{clash}</span>}
    </div>
  );
}

function HotkeysCard({ prefs, setPrefs }: { prefs: Prefs; setPrefs: SetPrefs }) {
  return (
    <Glass className="px-6 py-1">
      <SettingRow icon={<Command size={16} />} title="切换模式" description="任何程序在前台时都能用"
        detail="适合 Tidepool 或不想用笔上按键时。需要包含 Ctrl / Alt / Shift / Win 之一（F13–F24 可单独使用）。">
        <HotkeyField label="切换模式快捷键" value={prefs.hotkeys.toggle_mode} onChange={(v) => setPrefs({ hotkeys: { toggle_mode: v } })}
          other={{ value: prefs.hotkeys.arm_toggle, name: '启用 / 暂停语音' }} />
      </SettingRow>
      <SettingRow icon={<AudioLines size={16} />} title="启用 / 暂停语音" description="点击输入框后按下组合键即可录入"
        detail="Esc 取消。需要包含 Ctrl / Alt / Shift / Win 之一（F13–F24 可单独使用）。两项不能用同一组合。">
        <HotkeyField label="启用暂停快捷键" value={prefs.hotkeys.arm_toggle} onChange={(v) => setPrefs({ hotkeys: { arm_toggle: v } })}
          other={{ value: prefs.hotkeys.toggle_mode, name: '切换模式' }} />
      </SettingRow>
    </Glass>
  );
}

/* The pen as a mouse, one row per gesture ("key gesture = action"). Learnable rows show
   the bound code; ③'s long press (6B) is built in. ④'s long press (6D) and the volume keys
   (78 / 79, measured 2026-10-12) have defaults; any row can be recorded again. */
const MOUSE_ROWS: { slot: string | null; title: string; hint: string; unbound?: string }[] = [
  { slot: 'airmouse_activity', title: '⑤ 按住 = 移动光标', hint: '单击 = 左键，双击 = 双击；演示模式下双击换工具' },
  { slot: null, title: '③ 长按 = 抓起', hint: '6B · 按住左键去框选、拖动，再按一下 ③ 放下' },
  { slot: 'right_click', title: '④ 长按 = 右键', hint: '弹出右键菜单；笔同时发的 B 会被拦下，演示模式下照常黑屏', unbound: '点“录制”，长按 ④ 一次' },
  { slot: 'airmouse_wheel_up', title: '按住 ⑤ + 音量 + = 上滚', hint: '按一下滚一段，按住持续滚动；演示放大镜时放大' },
  { slot: 'airmouse_wheel_down', title: '按住 ⑤ + 音量 − = 下滚', hint: '按一下滚一段，按住持续滚动；演示放大镜时缩小' },
  { slot: 'airmouse_ctrl', title: '⑧ 按住 = Ctrl', hint: '配合单击 ⑤ 多选；演示模式下按住画标注、短按撤销' },
];

function AirMouseCard({ prefs, setPrefs }: { prefs: Prefs; setPrefs: SetPrefs }) {
  const bindings = useStore((s) => s.bindings);
  // From the live device list (B34): a receiver plugged in after start is seen at once.
  const active = useStore((s) => baseusPresent(s.devices));
  const [learning, setLearning] = useLearning();
  const baseus = bindings?.devices?.baseus ?? {};
  async function learn(slot: string) {
    useStore.setState({ learn: null });
    if (await act('binding_learn', { device: 'baseus', slot })) setLearning({ device: 'baseus', slot });
  }
  async function reset(slot: string) {
    const data = await act<Bindings>('binding_reset', { device: 'baseus', slot });
    if (data) useStore.setState({ bindings: data });
  }
  async function clear(slot: string) {
    const data = await act<Bindings>('binding_set', { device: 'baseus', slot, binding: null });
    if (data) useStore.setState({ bindings: data });
  }
  return (
    <Glass className="px-6 py-1">
      <SettingRow icon={<MousePointerClick size={16} />} title="飞鼠变成完整的鼠标" description={`单击 ⑤ 左键，长按 ④ 右键，按住 ⑤ + 音量键滚动${active ? '' : ' · 接收器连接后生效'}`}
        detail={`输入、笔记模式下：单击 ⑤ = 左键，双击 ⑤ = 双击，长按 ③ 抓起、再按 ③ 放下，长按 ④ = 右键；按住 ⑤ + 音量 +/− = 上下滚动（演示模式用放大镜时缩放）。③④ 短按始终翻页。“按住 ⑤ + 音量键”是唯一的组合；不按 ⑤ 时音量键保持原功能。键盘钩子分不清是哪块键盘：抓起时键盘上的 PgUp 会放下。${prefs.general?.run_elevated ? '' : '普通权限运行时点不到管理员权限的窗口，可在“通用 → 兼容管理员权限窗口”开启。'}`}>
        <Switch label="飞鼠鼠标" checked={prefs.airmouse.enabled} onChange={(v) => setPrefs({ airmouse: { enabled: v } })} />
      </SettingRow>
      <div className="well my-2" style={{ opacity: prefs.airmouse.enabled ? 1 : .55, transition: 'opacity .3s ease' }}>
        {MOUSE_ROWS.map(({ slot, title, hint, unbound }) => {
          const binding = slot ? baseus[slot] : undefined;
          const detail = binding ? `${bindingDetail(binding)} · ${hint}`
            : slot ? `未绑定 · ${unbound ?? hint}` : hint;
          return (
            <div key={title} data-mouse-row={slot ?? 'grab'} className="binding-row grid items-center gap-3 px-4 py-2"
              style={{ gridTemplateColumns: 'minmax(128px,176px) minmax(0,1fr) auto' }}>
              <span className="truncate text-[13px] font-semibold">{title}</span>
              <span className={`text-[12px] leading-snug ${slot && !binding ? '' : 'faint'}`}>{detail}</span>
              {slot ? (
                <div className="flex gap-1">
                  <button className="btn btn-sm" onClick={() => learn(slot)}>录制</button>
                  {/* Every row here has a default: a cleared one can go back to it too. */}
                  {!binding?.default && <button className="btn btn-ghost btn-sm btn-icon" onClick={() => reset(slot)} title="恢复默认" aria-label="恢复默认"><RotateCcw size={14} /></button>}
                  {binding && <button className="btn btn-ghost btn-sm btn-icon" onClick={() => clear(slot)} title="解除绑定" aria-label="解除绑定"><X size={14} /></button>}
                </div>
              ) : <span className="chip" style={{ height: 22, fontSize: 11 }}>内置</span>}
            </div>
          );
        })}
      </div>
      <SettingRow title="放映时保持原样" description="PowerPoint / WPS 全屏放映时不点击、不滚动"
        detail="放映时不点击、不抓起、不弹右键菜单、不滚动（放大镜调倍数除外），长按 ④ 照常黑屏。">
        <Switch label="放映时保持原样" checked={prefs.airmouse.skip_slideshow} onChange={(v) => setPrefs({ airmouse: { skip_slideshow: v } })} />
      </SettingRow>
      <LearnDialog open={learning} onClose={() => setLearning(null)} />
    </Glass>
  );
}

function PresentCard() {
  const tool = useStore((s) => s.tool);
  const mode = useStore((s) => s.mode);
  const prefs = useStore((s) => s.prefs);
  // While the slider is dragged its words follow the thumb (B29), not the saved value.
  const [zoomDraft, setZoomDraft] = useState<number | null>(null);
  const zoom = zoomText(zoomDraft ?? prefs?.present?.zoom ?? 200);
  const tools: { id: Tool; label: string; hint: string; icon: typeof Zap }[] = [
    { id: 'laser', label: '数码激光', hint: '带拖尾的红点', icon: Zap },
    { id: 'spotlight', label: '聚光灯', hint: '其余区域变暗', icon: Flashlight },
    { id: 'magnifier', label: '放大镜', hint: `光标处放大 ${zoom} 倍`, icon: ZoomIn },
    { id: 'mouse', label: '只用飞鼠', hint: '不显示任何效果', icon: MousePointer2 },
  ];
  async function setZoom(value: number) {
    const data = await act<Prefs>('prefs_set', { patch: { present: { zoom: value } } });
    if (data) useStore.setState({ prefs: data });
  }
  async function setHide(value: boolean) {
    const data = await act<Prefs>('prefs_set', { patch: { present: { hide_cursor: value } } });
    if (data) useStore.setState({ prefs: data });
  }
  return (
    <Glass className="px-6 pb-1 pt-5">
      <p className="muted flex items-center gap-1 text-[12.5px]">长按 ⑦ 切到演示，按住 ⑤ 使用当前工具，双击 ⑤ 换下一个{mode === 'present' ? '' : ' · 当前不在演示模式'}
        <InfoTip label="演示" text="在任何窗口上都能用：PPT、网页、PDF、桌面。单击 ⑤ 不点击；按一下 ② 常亮激光，再按一下关闭；⑧ 按住画标注、短按撤销。③④ 照常翻页，长按 ③ 开始放映、长按 ④ 黑屏；按住 ⑤ + 音量 +/− 上下滚动（用放大镜时调倍数）。⑥ 仍可语音输入。" /></p>
      <div className="mode-present mt-4 grid gap-2" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(128px, 1fr))' }}>
        {tools.map((t) => {
          const on = tool === t.id;
          const Icon = t.icon;
          return (
            <div key={t.id} className="relative">
              <button aria-pressed={on} onClick={() => act('set_tool', { tool: t.id })} className={`tool-tile ${t.id !== 'mouse' ? 'has-try' : ''}`}>
                {on && <motion.span layoutId="tool-thumb" className="tool-thumb" transition={spring.snappy} />}
                <span className="tool-ico relative"><Icon size={16} /></span>
                <span className="relative mt-2 block text-[13.5px] font-semibold">{t.label}</span>
                <span className="faint relative mt-0.5 block text-[11.5px]">{t.hint}</span>
              </button>
              {t.id !== 'mouse' && (
                <button className="btn btn-sm tool-try" onClick={() => act('preview_tool', { tool: t.id })} title="在光标处显示 3 秒，不需要笔">
                  <Play size={11} />试看 3 秒
                </button>
              )}
            </div>
          );
        })}
      </div>
      {prefs && (
        <SettingRow title="使用激光 / 聚光灯时隐藏鼠标指针" description="只显示红点，和硬件激光笔一样" detail="松开、换模式或退出时立即恢复。">
          <Switch label="隐藏鼠标指针" checked={prefs.present?.hide_cursor ?? true} onChange={setHide} />
        </SettingRow>
      )}
      {prefs && (
        <SettingRow title="放大镜倍数" description={`${zoom} 倍`} detail="按住 ⑤ 使用放大镜时，按笔侧面的音量 + / − 也能随时调节（按住连续调）。">
          <Range label="放大镜倍数" min={125} max={400} step={25} value={prefs.present?.zoom ?? 200} className="w-[180px]"
            onChange={(v) => setZoom(v)} onDraft={setZoomDraft} />
        </SettingRow>
      )}
    </Glass>
  );
}

/** '2.25' 倍 from a zoom percentage (no trailing zeros). */
const zoomText = (zoom: number) => (zoom / 100).toFixed(2).replace(/\.?0+$/, '');

/* busy: a press that has to wait (two short taps, only while nobody records); latch_off: a
   Baseus pen reported its microphone off. */
const CUES: [string, string][] = [
  ['mode_input', '切到输入'], ['mode_notes', '切到笔记'], ['mode_present', '切到演示'], ['start_input', '开始 · 输入'], ['start_notes', '开始 · 笔记'],
  ['stop', '结束收音'], ['done_input', '已输入'], ['done_notes', '已保存'], ['error', '出错'], ['armed', '启用'], ['disarmed', '暂停'],
  ['busy', '请稍候'], ['latch_off', '笔麦关闭'],
];

function SoundsCard({ prefs, setPrefs }: { prefs: Prefs; setPrefs: SetPrefs }) {
  return (
    <Glass className="px-6 py-1">
      <SettingRow title="声音提示" description="三种模式音色不同" detail="输入清脆上扬，笔记温暖下行，演示柔和铺开。">
        <Switch label="声音提示" checked={prefs.sounds.enabled} onChange={(v) => setPrefs({ sounds: { enabled: v } })} />
      </SettingRow>
      <SettingRow title="保持音频设备唤醒" description="不让音箱、耳机休眠吞掉提示音"
        detail="蓝牙音箱 / 耳机、显示器音频安静几秒后会休眠，吞掉第一声提示音。开启后保持一个听不见的音频流（蓝牙设备会稍多耗一点电）；没插翻页笔、或用电池且 30 分钟没有笔的活动时自动停止。">
        <Switch label="保持音频设备唤醒" checked={prefs.sounds.keep_awake ?? true} disabled={!prefs.sounds.enabled} onChange={(v) => setPrefs({ sounds: { keep_awake: v } })} />
      </SettingRow>
      <SettingRow title="音量">
        <Segmented label="提示音音量" value={prefs.sounds.volume} onChange={(volume) => setPrefs({ sounds: { volume } })}
          options={[{ value: 'low', label: '低' }, { value: 'medium', label: '中' }, { value: 'high', label: '高' }]} />
      </SettingRow>
      <div className="grid grid-cols-2 gap-1 py-3">
        {CUES.map(([name, label]) => (
          <button key={name} className="btn btn-ghost btn-sm cue justify-start" disabled={!prefs.sounds.enabled} onClick={() => act('sound_preview', { name })}>
            <span className="cue-play"><Play size={10} fill="currentColor" /></span>{label}
          </button>
        ))}
      </div>
    </Glass>
  );
}

function CapsuleCard({ prefs, setPrefs }: { prefs: Prefs; setPrefs: SetPrefs }) {
  const [monitors, setMonitors] = useState<OverlayMonitor[]>([]);
  const [loading, setLoading] = useState(true);
  const [placing, setPlacing] = useState(false);
  const [monitorError, setMonitorError] = useState('');
  const [lingerDraft, setLingerDraft] = useState<number | null>(null);
  const selected = prefs.overlay.monitor ?? '';
  const scope = prefs.overlay.all_monitors ? 'all' : selected ? 'one' : 'primary';
  const anchor = prefs.overlay.anchor ?? 'top-center';
  const name = (value: string) => value.replace(/^\\\\\.\\DISPLAY(\d+)$/i, '显示器 $1');
  const refreshMonitors = useCallback(async () => {
    setLoading(true);
    try {
      const displays = await shell.overlayMonitors();
      if (!displays?.length) throw new Error('暂时无法读取显示器列表，请刷新重试。');
      setMonitors(displays);
      setMonitorError('');
    } catch (error) { setMonitorError(String((error as Error).message || error)); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { refreshMonitors(); }, [refreshMonitors]);
  const missing = scope === 'one' && !!selected && !monitors.some(m => m.name === selected);
  async function place(patch: Record<string, unknown>) {
    setPlacing(true);
    try { await setPrefs({ overlay: { ...patch, position: null, positions: {} } }); }
    finally { setPlacing(false); }
  }
  async function chooseScope(value: string) {
    await place({ all_monitors: value === 'all', monitor: value === 'one' ? (selected || monitors.find(m => m.name)?.name || null) : null });
  }
  async function resetPosition() {
    setPlacing(true);
    try { await shell.overlayResetPosition(); }
    catch (error) { useStore.getState().notify(String(error), 'error'); }
    finally { setPlacing(false); }
  }
  return (
    <Glass className="px-6 py-1">
      <SettingRow title="灵动胶囊" description="桌面上显示模式、声线和笔记便签"
        detail="切换时显示当前模式，录音时显示声线（有可靠的实时文字时一并显示），笔记模式下展开成便签。置顶但不抢输入焦点。">
        <Switch label="灵动胶囊" checked={prefs.overlay.enabled} onChange={(v) => setPrefs({ overlay: { enabled: v } })} />
      </SettingRow>
      <SettingRow title="切换时显示">
        <Switch label="切换时显示" checked={prefs.overlay.on_switch} disabled={!prefs.overlay.enabled} onChange={(v) => setPrefs({ overlay: { on_switch: v } })} />
      </SettingRow>
      <SettingRow title="保存后停留" description={`${lingerDraft ?? prefs.overlay.linger_seconds} 秒后收起便签；点图钉可一直保留。`}>
        <Range label="保存后停留" min={2} max={30} value={prefs.overlay.linger_seconds} className="w-[130px]" disabled={!prefs.overlay.enabled}
          onChange={(v) => setPrefs({ overlay: { linger_seconds: v } })} onDraft={setLingerDraft} />
      </SettingRow>
      <SettingRow title="显示屏幕">
        <div className="flex max-w-[230px] flex-col items-stretch gap-2">
          <select className="field text-[12px]" aria-label="胶囊显示范围" value={scope} disabled={loading || placing}
            onChange={(event) => chooseScope(event.target.value)}>
            <option value="primary">跟随主显示器（默认）</option>
            <option value="one" disabled={!selected && !monitors.some(m => m.name)}>指定一块屏幕</option>
            <option value="all">所有屏幕同时显示</option>
          </select>
          {scope === 'one' && <select className="field text-[12px]" aria-label="胶囊显示器" value={selected} disabled={loading || placing}
            onChange={(event) => place({ monitor: event.target.value, all_monitors: false })}>
            {missing && <option value={selected}>{name(selected)}（未连接）</option>}
            {monitors.map((m, index) => <option key={m.name ?? `unnamed-${index}`} value={m.name ?? `unnamed-${index}`} disabled={!m.name}>
              {m.name ? name(m.name) : '无名称显示器'}{m.primary ? ' · 主屏' : ''} · {m.width}×{m.height}
            </option>)}
          </select>}
          <button className="btn btn-ghost btn-sm self-end" disabled={loading} onClick={refreshMonitors} aria-label="刷新显示器">
            <RotateCcw size={13} className={loading ? 'animate-spin' : ''} />刷新
          </button>
        </div>
      </SettingRow>
      <SettingRow title="预设位置" description={ANCHORS.find(item => item.value === anchor)?.label}>
        <div className="flex flex-col items-end gap-2">
          <div className="grid grid-cols-3 gap-1 rounded-xl p-1.5" role="group" aria-label="胶囊预设位置"
            style={{ border: '1px solid var(--hair)', background: 'var(--field)' }}>
            {ANCHORS.map(item => <button key={item.value} className="btn btn-ghost h-7 w-8 min-w-0 p-0"
              aria-label={item.label} title={item.label} aria-pressed={anchor === item.value} disabled={placing}
              onClick={() => place({ anchor: item.value as OverlayAnchor })}
              style={anchor === item.value ? { background: 'var(--brand)', color: '#fff' } : { color: 'var(--text-faint)' }}>
              <span className="h-1.5 w-3 rounded-full" style={{ background: 'currentColor', opacity: anchor === item.value ? 1 : .4 }} />
            </button>)}
          </div>
          <button className="btn btn-ghost btn-sm" disabled={placing} onClick={resetPosition}>恢复预设位置</button>
        </div>
      </SettingRow>
      <p className="faint pb-4 text-[12px]">{monitorError.replace(/[^。！？]$/, '$&。') || (missing && !loading
        ? '所选屏幕未连接，暂用主屏；接回后自动恢复。'
        : scope === 'all' ? '每块屏幕同步显示；固定或收起会同步到所有胶囊。'
          : monitors.some(m => !m.name) ? '无名称的屏幕无法单独记住；仍可在所有屏幕上显示。' : '选择胶囊所在的屏幕和位置。')}
        可拖动胶囊调整，各屏分别记住；更换屏幕或预设位置后重新对齐。</p>
    </Glass>
  );
}

// The store keeps each packet object when newer packets arrive in the same millisecond.
const probeKeys = new WeakMap<ProbeEvent, number>();
let nextProbeKey = 0;
function probeKey(packet: ProbeEvent) {
  const existing = probeKeys.get(packet);
  if (existing !== undefined) return existing;
  const key = nextProbeKey++;
  probeKeys.set(packet, key);
  return key;
}

function ProbeCard() {
  const probe = useStore((s) => s.probe);
  const [on, setOn] = useState(false);
  // Leaving the page turns a running probe off, quietly (the core may be restarting).
  const onRef = useRef(false);
  onRef.current = on;
  useEffect(() => () => { if (onRef.current) call('probe', { enabled: false }).catch(() => {}); }, []);
  // A restarted core probes nothing.
  const starts = useStore((s) => s.coreStarts);
  useEffect(() => setOn(false), [starts]);
  async function toggle(value: boolean) {
    if (await act('probe', { enabled: value })) setOn(value);
    if (value) useStore.setState({ probe: [] });
  }
  return (
    <Glass className="px-6 py-1">
      <SettingRow icon={<Radar size={16} />} title="按键探测" description="只读显示接收器收到的报文" detail="用来确认 BS-OH085 和 PV60 每个键发出的键码。">
        <Switch label="按键探测" checked={on} onChange={toggle} />
      </SettingRow>
      <AnimatePresence initial={false}>
        {on && (
          <motion.div key="probe" initial={{ height: 0, opacity: 0 }} animate={{ height: 'auto', opacity: 1 }} exit={{ height: 0, opacity: 0 }} transition={spring.soft} className="overflow-hidden">
            <div className="scroll num glass-flat mb-4 max-h-[180px] space-y-1 px-3 py-2 text-[12.5px]">
              {probe.length === 0 && <p className="faint m-0 flex items-center gap-2 py-1"><span className="listen-dot" />按一下笔上的键…</p>}
              {probe.map((p) => (
                <motion.div key={probeKey(p)} className="flex gap-3" initial={{ opacity: 0, x: -6 }} animate={{ opacity: 1, x: 0 }}>
                  <span className="faint w-[70px]">{new Date(p.at).toLocaleTimeString('zh-CN')}</span>
                  <span className="w-[80px] font-semibold">{p.interface}</span>
                  <span>{p.code ? `键码 ${p.code}${p.label ? ` ${p.label}` : ''}` : p.vk != null ? `VK ${p.vk.toString(16).toUpperCase()} ${p.down ? '按下' : '松开'}`
                    : p.wheel != null ? `滚轮 ${p.wheel > 0 ? '+' : ''}${p.wheel}` : p.buttons != null ? `鼠标按钮 0x${p.buttons.toString(16)}` : p.hex}</span>
                </motion.div>
              ))}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </Glass>
  );
}
