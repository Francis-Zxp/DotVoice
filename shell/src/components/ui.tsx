import { AnimatePresence, motion, type HTMLMotionProps } from 'motion/react';
import { Info, TriangleAlert } from 'lucide-react';
import type { CSSProperties, ReactElement, ReactNode, Ref, RefObject } from 'react';
import { cloneElement, useEffect, useId, useImperativeHandle, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { batteryTone, type RosterState } from '../lib/devices';
import { useStore } from '../lib/store';
import { trapTab } from '../lib/wizard';
import { tipPosition } from '../lib/tooltip';
import { glassOn, LENS, useLens, type LensElement, type LensSpec } from '../lib/liquidGlass';

/* Motion vocabulary: one snappy spring for thumbs and pills, one soft spring
   for surfaces, one quick ease for fades. */
export const spring = {
  snappy: { type: 'spring', stiffness: 560, damping: 40, mass: .8 },
  soft: { type: 'spring', stiffness: 340, damping: 32 },
  gentle: { type: 'spring', stiffness: 220, damping: 28 },
} as const;
export const ease = [0.32, 0.72, 0, 1] as const;

type LiquidSurfaceProps = Omit<HTMLMotionProps<'div'>, 'ref' | 'children'> & {
  as?: 'div' | 'span' | 'section' | 'button'; lens?: LensSpec | null; ref?: Ref<HTMLElement>; children?: ReactNode;
};
export function LiquidSurface({ as = 'div', lens = LENS.bar, ref: forwardedRef, className = '', children, onPointerMove, ...rest }: LiquidSurfaceProps) {
  const ref = useRef<HTMLElement>(null);
  const reduced = useReducedMotion();
  useLens(ref, lens, !reduced);
  useImperativeHandle(forwardedRef, () => ref.current!);
  const Tag = motion[as] as typeof motion.div;
  return (
    <Tag ref={ref as RefObject<HTMLDivElement>} className={`lg lg-surface ${className}`} {...rest}
      onPointerMove={(e) => {
        const box = e.currentTarget.getBoundingClientRect();
        e.currentTarget.style.setProperty('--px', `${e.clientX - box.left}px`);
        e.currentTarget.style.setProperty('--py', `${e.clientY - box.top}px`);
        onPointerMove?.(e);
      }}>
      <i className="lg-back" aria-hidden="true" /><i className="lg-rim" aria-hidden="true" />{children}
    </Tag>
  );
}

/** A sibling above the buttons refracts the text it crosses while it travels; at rest it
    sits under the labels, whose text its backdrop blur would otherwise soften. Actual
    dimensions follow the spring, so its corner patches never stretch with a FLIP scale. */
export function LensThumb({ host, index, lens, reduced, className = '' }: {
  host: RefObject<HTMLElement | null>; index: number; lens: LensSpec; reduced: boolean; className?: string;
}) {
  const ref = useRef<HTMLSpanElement>(null), previous = useRef<{ x: number; y: number; width: number } | null>(null), started = useRef(0);
  const [box, setBox] = useState({ x: 0, y: 0, width: 0, height: 0 });
  const [moving, setMoving] = useState(false);
  useLens(ref, moving && !reduced ? lens : null);
  useLayoutEffect(() => {
    // The child layout effect runs before its parent's host ref is attached.
    const el = host.current ?? ref.current?.parentElement;
    if (!el) return;
    const sync = () => {
      const button = el.querySelectorAll<HTMLElement>(':scope > button')[index];
      if (!button) return;
      const x = button.offsetLeft, y = button.offsetTop, width = button.offsetWidth;
      const changed = previous.current != null && (previous.current.x !== x || previous.current.y !== y || previous.current.width !== width);
      previous.current = { x, y, width };
      if (changed && !reduced && glassOn()) {
        started.current = performance.now(); setMoving(true);
        window.dispatchEvent(new CustomEvent('lg-activity', { detail: 420 }));
      }
      setBox({ x, y, width, height: button.offsetHeight });
    };
    sync();
    const observer = new ResizeObserver(sync); observer.observe(el);
    for (const child of el.querySelectorAll(':scope > button')) observer.observe(child);
    // A theme can move the buttons without resizing anything; it usually arrives after this first measure.
    const theme = new MutationObserver(sync);
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class'] });
    return () => { observer.disconnect(); theme.disconnect(); };
  }, [host, index, reduced]);
  useEffect(() => { if (reduced) setMoving(false); }, [reduced]);
  return (
    <motion.span ref={ref} className={`lg lg-thumb ${className}`} aria-hidden="true" data-moving={moving || undefined}
      style={{ position: 'absolute', left: 0, top: 0, borderRadius: lens.r, pointerEvents: 'none', zIndex: moving ? 3 : 0 }}
      initial={false} animate={{ x: box.x, y: box.y, width: box.width, height: box.height,
        scaleX: moving && !reduced ? [1, 1.14, 1] : 1, scaleY: moving && !reduced ? [1, .9, 1] : 1 }}
      transition={reduced ? { duration: 0 } : { ...spring.snappy, scaleX: { duration: .42, ease }, scaleY: { duration: .42, ease } }}
      onUpdate={(value) => {
        const el = ref.current as LensElement | null;
        if (!el || !moving) return;
        const t = Math.min(1, (performance.now() - started.current) / 420), pulse = Math.sin(Math.PI * t);
        el.dataset.boost = String(1 + .7 * pulse); el.dataset.stretch = String(1 + .14 * pulse);
        el.__lens?.resize(Math.round(Number(value.width) || el.offsetWidth), el.offsetHeight);
        el.__lens?.setBoost(1 + .7 * pulse);
      }}
      onAnimationComplete={(target) => {
        // A superseded target can finish after the next trip's layout effect.
        if (!moving || typeof target !== 'object' || Array.isArray(target) || target.x !== box.x || target.y !== box.y || target.width !== box.width || target.height !== box.height) return;
        const el = ref.current;
        if (el) { delete el.dataset.boost; delete el.dataset.stretch; }
        setMoving(false);
      }}>
      <i className="lg-back" /><i className="lg-rim" />
    </motion.span>
  );
}

export function Glass({ className = '', children, as = 'section', style, ...rest }: {
  className?: string; children: ReactNode; as?: 'section' | 'article' | 'div'; style?: CSSProperties; id?: string;
  'aria-label'?: string;
}) {
  const Tag = as;
  return <Tag className={`glass ${className}`} style={style} {...rest}>{children}</Tag>;
}

export function Switch({ checked, onChange, label, disabled }: { checked: boolean; onChange: (value: boolean) => void; label: string; disabled?: boolean }) {
  return (
    <label className="switch" title={label}>
      <input type="checkbox" role="switch" aria-label={label} checked={checked} disabled={disabled}
        onChange={(e) => onChange(e.target.checked)} />
      <span />
    </label>
  );
}

export function Segmented<T extends string>({ value, options, onChange, label, disabled, size }: {
  value: T; options: { value: T; label: string; icon?: ReactNode }[]; onChange: (value: T) => void; label: string;
  disabled?: boolean; size?: 'sm';
}) {
  const id = useId();
  const host = useRef<HTMLDivElement>(null), reduced = useReducedMotion();
  return (
    <div ref={host} className={`segmented ${size === 'sm' ? 'segmented-sm' : ''}`} role="group" aria-label={label}>
      {options.map((option) => (
        <button key={option.value} aria-pressed={option.value === value} disabled={disabled}
          onClick={() => option.value !== value && onChange(option.value)}>
          {option.value === value && <motion.i layoutId={id + 'thumb'} className="thumb legacy-thumb" transition={spring.snappy} />}
          <span>{option.icon}{option.label}</span>
        </button>
      ))}
      <LensThumb host={host} index={options.findIndex((option) => option.value === value)} lens={size === 'sm' ? LENS.segSmall : LENS.seg} reduced={reduced} />
    </div>
  );
}

/* One line of what the setting does; anything longer goes behind the (i) as `detail`. */
export function SettingRow({ title, children, description, icon, badge, detail }: {
  title: string; description?: ReactNode; children?: ReactNode; icon?: ReactNode; badge?: ReactNode; detail?: ReactNode;
}) {
  return (
    <div className="setting-row">
      {icon && <span className="setting-ico">{icon}</span>}
      <div className="min-w-0 flex-1">
        <div className="setting-title">
          <span className="min-w-0">{title}</span>
          {detail && <InfoTip text={detail} label={title} />}
          {badge}
        </div>
        {description && <div className="setting-desc">{description}</div>}
      </div>
      {children && <div className="flex shrink-0 items-center gap-2">{children}</div>}
    </div>
  );
}

/** A quiet (i) that keeps an explanation one hover away instead of on the page. */
export function InfoTip({ text, label }: { text: ReactNode; label: string }) {
  return (
    <Tip text={text}>
      <button type="button" className="info-btn" aria-label={`${label}：说明`}><Info size={13} /></button>
    </Tip>
  );
}

export function PageHeader({ eyebrow, title, children, meta }: { eyebrow?: string; title: string; children?: ReactNode; meta?: ReactNode }) {
  return (
    <header className="page-header">
      <div className="min-w-0">
        {eyebrow && <div className="eyebrow">{eyebrow}</div>}
        <h1 className="page-title">{title}{meta && <span className="page-meta">{meta}</span>}</h1>
      </div>
      {children && <div className="flex shrink-0 items-center gap-2">{children}</div>}
    </header>
  );
}

/** A section heading inside a page: a small label, an optional hint, actions on the right. */
export function SectionTitle({ title, hint, children }: { icon?: ReactNode; title: string; hint?: ReactNode; children?: ReactNode }) {
  return (
    <div className="section-title">
      <h2>{title}</h2>
      {hint && <span className="section-hint">{hint}</span>}
      {children && <span className="ml-auto flex items-center gap-2">{children}</span>}
    </div>
  );
}

/** A key number: small label, a large light figure with its unit, one quiet line under it. */
export function Stat({ label, value, unit, sub, className = '', style }: {
  label: ReactNode; value: ReactNode; unit?: ReactNode; sub?: ReactNode; className?: string; style?: CSSProperties;
}) {
  return (
    <div className={`stat ${className}`} style={style}>
      <div className="stat-label">{label}</div>
      <div className="stat-value num">{value}{unit != null && <span className="stat-unit">{unit}</span>}</div>
      {sub && <div className="stat-sub">{sub}</div>}
    </div>
  );
}

/** Tooltip in a portal, so rounded panels with overflow clipping never cut it. */
export function Tip({ text, children, side = 'top' }: { text: ReactNode; children: ReactElement<any>; side?: 'top' | 'bottom' }) {
  const [box, setBox] = useState<DOMRect | null>(null);
  const [position, setPosition] = useState<ReturnType<typeof tipPosition> | null>(null);
  const bubble = useRef<HTMLDivElement>(null);
  const reduced = useReducedMotion();
  const timer = useRef(0);
  const id = useId();
  const show = (e: { currentTarget: Element }) => {
    const target = e.currentTarget;
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => { setPosition(null); setBox(target.getBoundingClientRect()); }, 120);
  };
  const hide = () => { window.clearTimeout(timer.current); setBox(null); };
  useEffect(() => () => window.clearTimeout(timer.current), []);
  useLayoutEffect(() => {
    if (!box || !bubble.current) return;
    setPosition(tipPosition(box, { width: bubble.current.offsetWidth, height: bubble.current.offsetHeight },
      { width: window.innerWidth, height: window.innerHeight }, side));
  }, [box, side, text]);
  // The tip is placed once, from the trigger's box: scrolling or resizing closes it (a tip
  // opened by keyboard focus would otherwise stay where the trigger was).
  useEffect(() => {
    if (!box) return;
    const close = () => { window.clearTimeout(timer.current); setBox(null); };
    window.addEventListener('scroll', close, true);
    window.addEventListener('resize', close);
    return () => { window.removeEventListener('scroll', close, true); window.removeEventListener('resize', close); };
  }, [box]);
  const props = children.props as Record<string, any>;
  const trigger = cloneElement(children, {
    'aria-describedby': box ? id : undefined,
    onMouseEnter: (e: any) => { props.onMouseEnter?.(e); show(e); },
    onMouseLeave: (e: any) => { props.onMouseLeave?.(e); hide(); },
    onFocus: (e: any) => { props.onFocus?.(e); show(e); },
    onBlur: (e: any) => { props.onBlur?.(e); hide(); },
  });
  const placedSide = position?.side ?? side;
  return (
    <>
      {trigger}
      {createPortal(
        <AnimatePresence>
          {box && (
            <div ref={bubble} className="tip-anchor" style={{ left: position?.left ?? 0, top: position?.top ?? 0, visibility: position ? 'visible' : 'hidden' }}>
              <LiquidSurface lens={LENS.tip} id={id} role="tooltip" className="tip"
                initial={reduced ? { opacity: 0 } : { y: placedSide === 'top' ? 4 : -4, scale: .97 }} animate={reduced ? { opacity: 1 } : { y: 0, scale: 1 }}
                exit={{ opacity: 0, transition: { duration: .1 } }} transition={reduced ? { duration: .18 } : spring.snappy}>
                {text}
              </LiquidSurface>
            </div>
          )}
        </AnimatePresence>,
        document.body,
      )}
    </>
  );
}

/** Small battery glyph + percent. `null` shows a dash (honest "not reported"); `estimate`: worked
    out from the voltage (约); `stale`: an old reading or an absent pen (dimmed). */
/** `compact`: an estimate without the 约 (a dotted underline and the tooltip say it), for the tray. */
export function Battery({ percent, showText = true, stale = false, estimate = false, compact = false }: { percent: number | null; showText?: boolean; stale?: boolean; estimate?: boolean; compact?: boolean }) {
  const tone = batteryTone(percent);
  return (
    <span className="battery-wrap" data-tone={tone} data-stale={stale || undefined} data-estimate={estimate || undefined}
      title={estimate && percent != null ? '按电压估算' : undefined}>
      <span className="battery" aria-hidden="true"><i style={{ '--level': (percent ?? 0) / 100 } as CSSProperties} /></span>
      {showText && <span className="num">{percent == null ? '—' : `${estimate && !compact ? '约 ' : ''}${percent}%`}</span>}
    </span>
  );
}

/** Reduced motion: the in-app switch (外观 → 减少动态效果) or the Windows setting (animation
    effects off), followed while running. */
export function useReducedMotion() {
  const pref = useStore((s) => !!s.prefs?.appearance.reduced_motion);
  const os = useMedia('(prefers-reduced-motion: reduce)');
  return pref || os;
}

/* One look per device state (lib/devices RosterState). Recording is brand-indigo sound bars,
   never red; attention is amber with an icon (the words sit beside it); red only for errors. */
export function StateMark({ state, onColor = false }: { state: RosterState | 'idle'; onColor?: boolean }) {
  if (state === 'recording') {
    return <i className="live-bars" data-on-color={onColor || undefined} aria-hidden="true"><i /><i /><i /></i>;
  }
  if (state === 'attention') return <TriangleAlert size={12} strokeWidth={2.5} className="state-attention" aria-hidden="true" />;
  if (state === 'starting') return <i className="dot-ring" aria-hidden="true" />;
  return <i className="dot" data-on={state === 'ready' || undefined} data-tone={state === 'error' ? 'bad' : undefined}
    data-state={state === 'offline' ? 'offline' : undefined} aria-hidden="true" />;
}

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

/* A modal dialog owns the keyboard: focus moves into it when it opens, Tab and Shift+Tab stay
   inside, and focus returns to what opened it (if that is still on the page) when it closes. */
export function useModalFocus(ref: RefObject<HTMLElement | null>, open: boolean) {
  useEffect(() => {
    if (!open) return;
    const before = document.activeElement as HTMLElement | null;
    // The box mounts with its open animation: focus it once it is in the page.
    const frame = requestAnimationFrame(() => {
      const box = ref.current;
      if (box && !box.contains(document.activeElement)) box.focus({ preventScroll: true });
    });
    const onKey = (e: KeyboardEvent) => {
      const box = ref.current;
      if (e.key !== 'Tab' || !box) return;
      const items = [...box.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => el.getClientRects().length > 0);
      const index = trapTab(items.indexOf(document.activeElement as HTMLElement), items.length, e.shiftKey);
      if (index >= 0) { e.preventDefault(); items[index].focus(); }
      else if (!items.length) e.preventDefault();
    };
    window.addEventListener('keydown', onKey, true);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener('keydown', onKey, true);
      if (before?.isConnected) before.focus({ preventScroll: true });
    };
  }, [open, ref]);
}

/** Styled range: the filled part of the track follows the value. While dragged it reports the
    value under the thumb (`onDraft`, null once let go) so its label can follow, and saves once,
    on release (pointer, key or focus leaving), not on every step. */
export function Range({ value, min, max, step = 1, onChange, onDraft, label, disabled, className = '' }: {
  value: number; min: number; max: number; step?: number; onChange: (value: number) => unknown; onDraft?: (value: number | null) => void;
  label: string; disabled?: boolean; className?: string;
}) {
  const [draft, setDraft] = useState<number | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const pending = useRef<number | null>(null);
  const latest = useRef({ value, onChange, onDraft });
  latest.current = { value, onChange, onDraft };
  useEffect(() => {
    const el = input.current;
    if (!el) return;
    // The native 'change' fires once a drag ends (and per key step): the moment to save.
    const commit = async () => {
      const next = pending.current;
      if (next == null) return;
      pending.current = null;
      try { if (next !== latest.current.value) await latest.current.onChange(next); }
      finally { if (pending.current == null) { setDraft(null); latest.current.onDraft?.(null); } }
    };
    el.addEventListener('change', commit);
    el.addEventListener('blur', commit);
    return () => { el.removeEventListener('change', commit); el.removeEventListener('blur', commit); };
  }, []);
  const shown = draft ?? value;
  const p = ((shown - min) / (max - min)) * 100;
  return (
    <input ref={input} type="range" className={`range ${className}`} min={min} max={max} step={step} value={shown} aria-label={label}
      disabled={disabled} style={{ '--p': `${p}%` } as CSSProperties}
      onChange={(e) => { pending.current = Number(e.target.value); setDraft(pending.current); onDraft?.(pending.current); }} />
  );
}

export function Empty({ icon, title, children, className = '' }: { icon: ReactNode; title: string; children?: ReactNode; className?: string }) {
  return (
    <div className={`empty ${className}`}>
      <span className="empty-ico">{icon}</span>
      <p className="title-sm mt-3">{title}</p>
      {children && <div className="faint mx-auto mt-1 max-w-[300px] text-[12.5px] leading-relaxed">{children}</div>}
    </div>
  );
}

/* Small model glyphs for lists (the large illustrations live in DeviceArt). */
export function PenGlyph({ size = 18 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" aria-hidden="true">
      <g transform="rotate(38 12 12)">
        <rect x="8.6" y="1.8" width="6.8" height="20.4" rx="3.4" />
        <circle cx="12" cy="7.4" r="1.7" />
        <circle cx="12" cy="12.3" r=".9" fill="currentColor" stroke="none" />
        <path d="M10.9 16.6h2.2" />
      </g>
    </svg>
  );
}

export function TidepoolGlyph({ size = 18 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" aria-hidden="true">
      <circle cx="12" cy="12" r="8.6" />
      <path d="M7.4 12.4c1.1-2.4 2.2-2.4 3.1 0s2 2.4 3.1 0 2-2.4 3 0" />
    </svg>
  );
}

export function useMedia(query: string) {
  const [match, setMatch] = useState(() => typeof window !== 'undefined' && window.matchMedia(query).matches);
  useEffect(() => {
    const list = window.matchMedia(query);
    const update = () => setMatch(list.matches);
    update();
    list.addEventListener('change', update);
    return () => list.removeEventListener('change', update);
  }, [query]);
  return match;
}

/** Keep shared filters in the render tree: display:none disables their sampling. */
export function LiquidDefs() {
  return (
    <svg id="lg-defs" width="0" height="0" style={{ position: 'absolute' }} aria-hidden="true"><defs /></svg>
  );
}
