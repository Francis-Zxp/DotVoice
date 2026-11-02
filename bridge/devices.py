"""Device identities, selected explicitly. No default microphone fallback."""
PROFILES = {
    'baseus': {'id': 'baseus', 'name': 'BS-OH085', 'short': 'BS-OH085',
               'identity': 'VID_ABC8&PID_CA08', 'microphone': 'BaseusPresent',
               'validation': '长按 / 短按已实测', 'modes': ['native']},
    'pv60': {'id': 'pv60', 'name': 'PV60', 'short': 'PV60',
             'identity': 'VID_0611&PID_3001', 'microphone': 'Ai Pointer',
             # Only 单击切换: the voice key's down and up arrive together (~20-25 ms apart, trace
             # 2026-10-26) and its long press is the firmware air mouse, so 按住说话 cannot work.
             'validation': '协议适配 · 等待实机验收', 'modes': ['toggle']},
}


def pv60_mode(value):
    """A stored or requested PV60 mode as it is used: 'hold' (retired) and 'toggle' -> 'toggle';
    anything else None (not a mode)."""
    return 'toggle' if value in ('hold', 'toggle') else None


def get_profile(device):
    if device not in PROFILES:
        raise ValueError('不支持的设备型号')
    return PROFILES[device]


def available_profiles(found=None):
    """`found` is a RawMonitor device list; enumerate only when none is given."""
    if found is None:
        from .rawinput import devices
        found = devices(all_supported=True)
    paths = [d['path'].upper() for d in found]
    return [{**value, 'present': any(value['identity'] in path for path in paths)}
            for value in PROFILES.values()]
