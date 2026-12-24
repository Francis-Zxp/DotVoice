import { useEffect } from 'react';
import type { Prefs } from './types';

interface GlassConditions {
  theme: string; supported: boolean; transparency: boolean; contrast: boolean;
  forced: boolean; reduced: boolean; lite: boolean;
}

/** Both liquid-glass themes: 'glass' (dark) and 'glass-light' share the material, not the palette. */
export const isGlassTheme = (theme?: string | null) => theme === 'glass' || theme === 'glass-light';

export function glassMode(c: GlassConditions): 'off' | 'full' | 'lite' | 'solid' {
  if (!isGlassTheme(c.theme)) return 'off';
  if (!c.supported || c.transparency || c.contrast || c.forced || c.reduced) return 'solid';
  return c.lite ? 'lite' : 'full';
}

/** Only active frames count; an idle desktop cannot hide a slow animation in the average. */
export class FrameWatchdog {
  private elapsed = 0;
  private frames = 0;
  private slow = 0;
  private done = false;
  sample(ms: number): boolean | null {
    if (this.done || ms <= 0) return null;
    this.elapsed += ms;
    this.frames++;
    if (ms > 20) this.slow++;
    if (this.elapsed < 3000) return null;
    this.done = true;
    return this.slow / this.frames > .1;
  }
}

const LITE_KEY = 'dotvoice.glass-lite';
/** ms after a window woke (lib/rest): everything is painted anew, slowly, whatever the PC can do. */
const SETTLE = 1000;
const savedLite = () => {
  try { return localStorage.getItem(LITE_KEY) === '1'; } catch { return false; }
};

export function useGlassPolicy(appearance: Prefs['appearance'] | undefined) {
  useEffect(() => installGlassPolicy(appearance), [appearance?.theme, appearance?.reduce_transparency, appearance?.glass_lite]);
}

export function installGlassPolicy(appearance: Prefs['appearance'] | undefined) {
    const root = document.documentElement;
    const media = [matchMedia('(prefers-reduced-transparency: reduce)'), matchMedia('(prefers-contrast: more)'), matchMedia('(forced-colors: active)')];
    let lite = savedLite(), finished = false;
    let raf = 0, until = 0, last = 0, settled = 0;
    const watch = new FrameWatchdog();
    const sync = () => {
      const mode = glassMode({ theme: appearance?.theme ?? 'system',
        supported: CSS.supports('backdrop-filter', 'blur(1px) url(#a)'),
        transparency: media[0].matches, contrast: media[1].matches, forced: media[2].matches,
        reduced: !!appearance?.reduce_transparency, lite: lite || !!appearance?.glass_lite });
      root.classList.toggle('lg', mode === 'full');
      root.classList.toggle('lg-lite', mode === 'lite');
      root.classList.toggle('lg-solid', mode === 'solid');
    };
    const frame = (time: number) => {
      raf = 0;
      if (document.hidden || !root.classList.contains('lg')) { last = 0; return; }
      const decision = last ? watch.sample(time - last) : null;
      if (decision !== null) finished = true;
      last = time;
      if (decision) {
        lite = true;
        // The core's older preference schema does not yet accept glass_lite.
        try { localStorage.setItem(LITE_KEY, '1'); } catch { /* Session still degrades. */ }
        sync();
      }
      if (time < until && root.classList.contains('lg') && decision === null) raf = requestAnimationFrame(frame);
      else last = 0;
    };
    const activity = (event: Event) => {
      if (finished || !root.classList.contains('lg') || root.classList.contains('reduced') || document.hidden || performance.now() < settled) return;
      const duration = event instanceof CustomEvent ? Number(event.detail) || 500 : 500;
      until = performance.now() + duration;
      if (!raf) raf = requestAnimationFrame(frame);
    };
    const storage = (event: StorageEvent) => {
      if (event.key === LITE_KEY) { lite = savedLite(); sync(); }
    };
    const visibility = () => { cancelAnimationFrame(raf); raf = 0; last = 0; settled = performance.now() + SETTLE; };
    sync();
    media.forEach((m) => m.addEventListener('change', sync));
    window.addEventListener('lg-activity', activity);
    window.addEventListener('storage', storage);
    document.addEventListener('scroll', activity, { capture: true, passive: true });
    document.addEventListener('visibilitychange', visibility);
    return () => {
      cancelAnimationFrame(raf);
      media.forEach((m) => m.removeEventListener('change', sync));
      window.removeEventListener('lg-activity', activity);
      window.removeEventListener('storage', storage);
      document.removeEventListener('scroll', activity, true);
      document.removeEventListener('visibilitychange', visibility);
    };
}
