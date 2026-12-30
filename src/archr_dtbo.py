#!/usr/bin/env python

# https://pypi.org/project/fdt/
# pip install fdt

import os, posixpath, sys
import fdt
import math
from fractions import Fraction

# Bumped on every functional change so the website log can prove which
# build the browser is actually running. If you see an older value than
# the one shipped in main, the browser cached an old archr_dtbo.py and
# a hard refresh (Ctrl+F5) is needed.
ARCHR_DTBO_VERSION = '2026-12-30.cck'



def prop_default(panel, prop, default):
    try:
        return panel.get_property(prop).value
    except:
        return default

def _mode_fps(clock_khz, hor, ver):
    """Exact refresh rate of a mode, as a Fraction."""
    return Fraction(clock_khz * 1000, sum(hor) * sum(ver))

def _mode_line(clock, hor, ver, polarity_src, is_default):
    """One `M` line. Sync polarity is written only when the vendor mode
    asks for active-high sync: active-low is what the driver has always
    used, so lines for every known panel stay as they were."""
    line = (f"M clock={clock} horizontal={','.join(map(str, hor))} "
            f"vertical={','.join(map(str, ver))}")
    if polarity_src.get('hsync_high'):
        line += " hsync-active=1"
    if polarity_src.get('vsync_high'):
        line += " vsync-active=1"
    if is_default:
        line += " default=1"
    return line

def _best_totals(targetfps, clock, htotal, vtotal, perfectclock):
    """Search (clock, vtotal) so that clock / (htotal' * vtotal) lands as
    close as possible to targetfps, with htotal' within 5% above htotal and
    vtotal within 25% above vtotal. Integer arithmetic only: targetfps is a
    Fraction p/q, and htotal' = c*1000*q / (p*vt). Returns (clock, htotal',
    vtotal) or None."""
    p, q = targetfps.numerator, targetfps.denominator
    maxvtotal = round(Fraction(vtotal) * Fraction(5, 4))
    maxclock = round(Fraction(5, 4) * perfectclock)
    best = None  # (rem, den, c, vt); deviation is rem/den
    for vt in range(vtotal, maxvtotal + 1):
        den = p * vt
        # first c on the 10 kHz grid with num >= htotal * den
        cmin = -(-htotal * den // (1000 * q))
        if cmin > clock:
            cmin = clock + -(-(cmin - clock) // 10) * 10
        else:
            cmin = clock
        for c in range(cmin, maxclock, 10):
            num = c * 1000 * q
            # htotal <= num/den < htotal * 1.05
            if 20 * num >= 21 * htotal * den:
                break
            rem = num % den
            rem = min(rem, den - rem)
            if best is None:
                best = (rem, den, c, vt)
                continue
            # compare (rem/den, c, vt) with the best so far, exactly
            lhs, rhs = rem * best[1], best[0] * den
            if lhs < rhs or (lhs == rhs and (c, vt) < (best[2], best[3])):
                best = (rem, den, c, vt)
    if best is None:
        return None
    (_, _, c, vt) = best
    return (c, round(Fraction(c * 1000, 1) / targetfps / vt), vt)

def _init_prefix(panel, n=3):
    """The first n commands of the panel's init sequence, as hex strings."""
    iseq0 = panel.get_property("panel-init-sequence")
    if iseq0 is None:
        return []
    if hasattr(iseq0, 'value') and isinstance(iseq0.value, int):
        iseq = b''.join(map(lambda w: w.to_bytes(4, "big"), list(iseq0)))
    else:
        iseq = bytes(bytearray(iseq0))
    out = []
    while iseq and len(out) < n and len(iseq) >= 3:
        datalen = iseq[2]
        out.append(iseq[3:3 + datalen].hex())
        iseq = iseq[3 + datalen:]
    return out


# The 1024x768 panel of the Game Console R45H/R46H (init ee01 ea07 eb12).
# Under mainline dw-mipi-dsi it shows a picture only when its init sequence
# goes out without the command-mode reset (kernel patch 062, opt-in with
# "archr,init-in-video-mode"), with continuous clock (vendor 0xa03, no
# 0x400) and with the timing AURKNIX runs it at; the vendor's 60 MHz
# 80/60/60 stays black. Validated on an R45H-V22 (2026-11-25), together
# with LDO9 at 3.3 V always on for its Wi-Fi. Needs linux 26 or newer.
R46H_INIT = ['ee01', 'ea07', 'eb12']
# Issue #111: the R36S "Panel 4" DTB names a 58 MHz, 1440x515 mode "60Hz"
# (its 50Hz and 75Hz modes are the same numbers): it runs at 78.2 Hz, and
# games tied to 60 Hz stutter. dArkOS-SEN and AeolusUX ship this 59.94 Hz
# mode for the panel, and the reporter's console runs it; it becomes the
# default and the factory mode stays as an extra one.
PANEL4_FACTORY = (58000, [640, 300, 200, 300], [480, 17, 5, 13])
PANEL4_60HZ = {'clock': 29000, 'hor': [640, 46, 2, 44], 'ver': [480, 165, 2, 14]}

R46H_MODE = {'clock': 52272, 'hor': [1024, 24, 8, 33], 'ver': [768, 16, 8, 8],
             'hsync_high': False, 'vsync_high': False}
R46H_WIFI_UV = 3300000


def is_r46h_panel(panel):
    return panel is not None and _init_prefix(panel) == R46H_INIT


def panel_to_desc(panel, args):
    if 'name' in args:
        g_name = args['name'] + ' '
    else:
        g_name = ''
    comment = args.get('comment')
    logger = args.get('logger')
    log = logger.info if logger else (lambda msg: None)
    acc = []

    delays = [
            prop_default(panel, "prepare-delay-ms", 50),
            prop_default(panel, "reset-delay-ms", 50),
            prop_default(panel, "init-delay-ms", 50),
            prop_default(panel, "enable-delay-ms", 50),
            20  # ready -- no such timeout in legacy dtbs
            ]
    delays_str = ','.join(map(str, delays))

    fmtprop = panel.get_property("dsi,format")
    if fmtprop:
        fmt = ['rgb888', 'rgb666', 'rgb666_packed', 'rgb565'] [fmtprop.value]
    else:
        fmt = 'rgb888'
    lanes = panel.get_property("dsi,lanes").value
    flags = panel.get_property("dsi,flags").value
    # 0x400 is MIPI_DSI_CLOCK_NON_CONTINUOUS. It is added on purpose, not
    # copied: every panel_description validated on hardware so far runs
    # with it (the in-tree eeclone, rgb20s, magicx and batlexp DTS, the
    # minimal overlay that cleared the stripes on issue #44, and every
    # overlay this generator has produced), and the driver's own default
    # flags carry it too. Vendor DTBs say 0xa03 for a BSP 4.4 kernel; we
    # have no hardware result for that value under mainline dw-mipi-dsi,
    # so dropping the bit would be an untested change for every board.
    #
    # CCK (issue #136) leaves it out: an R36S Clone V20 (PCB 2025-05-18,
    # batch 2552) shows a duplicated, shifted picture with it and a correct
    # one with continuous clock (the reporter's kernel parameter
    # panel_generic_dsi.force_continuous_clock=1, mode e03 -> a03).
    r46h = is_r46h_panel(panel)
    if r46h:
        log("panel: R45H/R46H controller (init ee01 ea07 eb12): continuous clock, "
            "AURKNIX timing, init in video mode")
    elif 'CCK' in args['flags']:
        flags &= ~0x0400
        log(f"panel: continuous DSI clock (CCK): flags=0x{flags:x}, "
            "MIPI_DSI_CLOCK_NON_CONTINUOUS left out")
    else:
        flags |= 0x0400


    timings = panel.get_subnode("display-timings")
    if 'Dno' in args['flags']:
        # Skip original mode (it may be broken)
        native = None
    else:
        native = timings.get_property("native-mode").value

    # Collect vendor modes. All rates are exact Fractions: with floats the
    # search below used to pick a "better" clock for the vendor's own rate
    # out of rounding noise (issue #44: 40 MHz/hsync 120 became 40.76 MHz/
    # hsync 139).
    modes = {}
    native_mode = None
    for m in timings.nodes:
        clock_hz = m.get_property("clock-frequency").value
        clock = round(Fraction(clock_hz, 1000))
        hor = [
                m.get_property("hactive").value,
                m.get_property("hfront-porch").value,
                m.get_property("hsync-len").value,
                m.get_property("hback-porch").value,
                ]
        ver = [
                m.get_property("vactive").value,
                m.get_property("vfront-porch").value,
                m.get_property("vsync-len").value,
                m.get_property("vback-porch").value,
                ]

        mode = {'clock': clock, 'hor': hor, 'ver': ver,
                'hsync_high': prop_default(m, "hsync-active", 0) == 1,
                'vsync_high': prop_default(m, "vsync-active", 0) == 1}
        # Some vendor DTBs (e.g. R36S-V20 2025-05-18) omit `phandle` on
        # individual modes. A mode without a phandle can't be the native
        # default, so skip the comparison instead of crashing.
        phandle_prop = m.get_property("phandle")
        is_native = phandle_prop is not None and phandle_prop.value == native
        if is_native:
            native_mode = mode
            if clock * 1000 != clock_hz:
                log(f"native mode: clock {clock_hz} Hz rounded to {clock} kHz")
            for pol in ("pixelclk-active", "de-active"):
                if prop_default(m, pol, 0) == 1:
                    log(f"native mode: {pol}=1 has no field in the mode line, not carried")

        fps = _mode_fps(clock, hor, ver)
        if fps not in modes:
            modes[fps] = mode

    try:
        w = panel.get_property("width-mm").value
        h = panel.get_property("height-mm").value
    except:
        if args.diagonal:
            diag_mm = args.diagonal * 25.4
        else:
            diag_mm = 3.5 * 2.54

        randmode = list(modes.values())[0]
        hactive = randmode['hor'][0]
        vactive = randmode['ver'][0]
        pxdiag = math.sqrt(hactive*hactive + vactive*vactive)
        w = round(diag_mm * hactive/pxdiag)
        h = round(diag_mm * vactive/pxdiag)

    # G size=52,70 delays=2,1,20,120,50,20 format=rgb888 lanes=4 flags=0xe03
    acc += [f"G {g_name}size={w},{h} delays={delays_str} format={fmt} lanes={lanes} flags=0x{flags:x}", ""]

    # The vendor's native mode is copied verbatim and is the default. The
    # extra modes below are derived for common game rates and never replace
    # it.
    emitted = []
    native_fps = None
    if r46h and native_mode and native_mode['hor'][0] == 1024 and native_mode['ver'][0] == 768:
        native_mode = R46H_MODE
        modes = {_mode_fps(R46H_MODE['clock'], R46H_MODE['hor'], R46H_MODE['ver']): R46H_MODE}
    panel4_factory = None
    if native_mode and (native_mode['clock'], native_mode['hor'], native_mode['ver']) == PANEL4_FACTORY:
        panel4_factory = native_mode
        native_mode = dict(native_mode, **PANEL4_60HZ)
        log("panel: Panel 4 timings, whose native mode runs at 78.2 Hz: "
            "59.94 Hz (29 MHz) is the default, the factory mode stays as an extra one")
    if native_mode:
        native_fps = _mode_fps(native_mode['clock'], native_mode['hor'], native_mode['ver'])
        maybe_comment = f" # native fps={float(native_fps):.6f}" if comment else ""
        acc += [_mode_line(native_mode['clock'], native_mode['hor'], native_mode['ver'],
                           native_mode, True) + maybe_comment]
        emitted.append((native_mode['clock'], native_mode['hor'], native_mode['ver']))
    if panel4_factory:
        acc += [_mode_line(panel4_factory['clock'], panel4_factory['hor'], panel4_factory['ver'],
                           panel4_factory, False)
                + (" # factory 60Hz mode, fps=78.211" if comment else "")]
        emitted.append((panel4_factory['clock'], panel4_factory['hor'], panel4_factory['ver']))

    # Based on vendor modes construct a better set of modes
    # https://tasvideos.org/PlatformFramerates
    # 50, 60        -- generic
    # */1.001       -- NTSC hack with 1001 divisor
    # 50.0070       -- PAL NES  https://www.nesdev.org/wiki/Cycle_reference_chart
    # 60.0988       -- NTSC NES
    # 54.8766       -- src/mame/toaplan/twincobr.cpp
    # 57.5          -- src/mame/kaneko/snowbros.cpp
    # 59.7275       -- https://en.wikipedia.org/wiki/Game_Boy
    # 75.47         -- https://ws.nesdev.org/wiki/Display
    common_fpss = [Fraction(50000, 1001), Fraction(50), Fraction('50.0070'),
                   Fraction('57.5'), Fraction('59.7275'), Fraction(60000, 1001),
                   Fraction(60), Fraction('60.0988'), Fraction('75.47'),
                   Fraction(90), Fraction(120)]
    # The R46H panel runs one validated mode only.
    for targetfps in ([] if r46h else common_fpss):
        if targetfps == native_fps:
            continue
        warn = ""
        # nearest fps to base on
        greaterfps = [fps for fps in modes.keys() if fps >= targetfps]
        if greaterfps == []:
            basefps = max(modes.keys())
            basemode = modes[basefps]
            clock = None
        else:
            # Trust original clock. If real clock differs, maybe make a whitelist or blacklist here
            basefps = min(greaterfps)
            basemode = modes[basefps]
            clock = basemode['clock']
        hor = basemode['hor'].copy()
        ver = basemode['ver'].copy()
        # Assume original totals are minimal for the panel at this clock
        htotal = sum(hor)
        vtotal = sum(ver)
        perfectclock = targetfps*htotal*vtotal/1000
        if not clock:
            warn = "(CAN FAIL) "
            # This may fail, but worth trying. Round up to 10kHz
            clock = math.ceil(perfectclock/10)*10
        elif clock > Fraction(5, 4)*perfectclock:
            # Too much deviation may cause no image
            clock = math.ceil(perfectclock/10)*10

        found = _best_totals(targetfps, clock, htotal, vtotal, perfectclock)
        if found is None:
            acc += [f"# failed to find mode for fps={float(targetfps):.6f} c={clock} h={htotal} v={vtotal}"]
            continue
        (newclock, newhtotal, newvtotal) = found
        expectedfps = Fraction(newclock*1000, newvtotal*newhtotal)
        hor[2] += newhtotal - htotal
        ver[2] += newvtotal - vtotal
        key = (newclock, hor, ver)
        if expectedfps == native_fps or key in emitted:
            continue
        emitted.append(key)
        # Without a native mode the 60 Hz one is the default, as before.
        is_default = native_mode is None and targetfps == 60
        maybe_comment = f" # {warn}fps={float(expectedfps):.6f} (target={float(targetfps):.6f})" if comment else ""
        acc += [_mode_line(newclock, hor, ver, basemode, is_default) + maybe_comment]

    acc += [""]

    iseq0 = panel.get_property("panel-init-sequence")
    if (hasattr(iseq0, 'value')) and (isinstance(iseq0.value, (int))):
        iseq = b''.join(map(lambda w : w.to_bytes(4, "big"), list(iseq0)))
    else:
        iseq = bytearray(iseq0)

    while iseq:
        cmd = iseq[0]
        wait = iseq[1]
        datalen = iseq[2]
        iseq = iseq[3:]

        data = iseq[0:datalen]
        iseq = iseq[datalen:]

        # The driver reads wait= as hex in older builds and as decimal with
        # an optional 0x in newer ones; an explicit 0x means the same in both.
        maybe_wait = f" wait=0x{wait:x}" if (wait) else ""
        maybe_comment = f" # orig_cmd=0x{cmd:x}" if comment else ""
        acc += [f"I seq={data.hex()}{maybe_wait}{maybe_comment}"]

    return acc

def node_by_phandle(dt, phandle):
    nodes = [p.parent
             for p in dt.search('phandle', fdt.ItemType.PROP_WORDS)
             if p.value == phandle]
    return nodes[0]

def dt_path(node):
    """Full device tree path of a node. Always joined with '/': os.path
    is ntpath on Windows and gave '/pinctrl\\gpio3@ff260000', which
    matches nothing in __symbols__ (issue #51)."""
    return posixpath.join(node.path, node.name)

def resolve_phandle(dt, phandle):
    return dt_path(node_by_phandle(dt, phandle))

def add_overlay(overlay, path):
    for f in range(100):
        nodename = 'fragment@' + str(f)
        if overlay.exist_node(nodename):
            pass
        else:
            fragnode = fdt.Node(nodename)
            if path[0] == '&':
                fragnode.set_property('target', 0xffffffff)
                # Appended: the label may already fix up other places.
                add_fixup(overlay, path[1:], '/'+nodename+':target:0')
            else:
                fragnode.set_property('target-path', path)
            overlay.add_item(fragnode)
            ovlnode = fdt.Node('__overlay__')
            fragnode.append(ovlnode)
            return ovlnode

def add_fixup(overlay, label, fixup_path):
    if overlay.exist_node('__fixups__'):
        fixups = overlay.get_node('__fixups__')
    else:
        fixups = fdt.Node('__fixups__')
        overlay.add_item(fixups)
    prev_paths = fixups.get_property(label)
    if prev_paths:
        fixups.set_property(label, prev_paths.data + [fixup_path])
    else:
        fixups.set_property(label, [fixup_path])

def add_local_fixup(overlay, parent_path, name):
    overlay.set_property(name, 0, path='__local_fixups__'+parent_path)

def add_gpio_vol_keys(dt, overlay, gpio_keys_ovl):
    symbols = dt.get_node('__symbols__')

    keydata = dt.get_node('/play_joystick').get_property('key-gpios').data
    pindata = dt.get_node('/pinctrl/buttons/gpio-key-pin').get_property('rockchip,pins').data
    # extract volume keys from array
    vol_up = keydata[14*3:15*3]
    vol_up_pin = pindata[14*4:15*4]
    vol_dn = keydata[15*3:16*3]
    vol_dn_pin = pindata[15*4:16*4]

    gpio_path = resolve_phandle(dt, vol_up[0])
    gpio_sym = [p.name for p in symbols.props if p.value == gpio_path][0]
    gpio_phandle = 0xffffffff

    pins_path = gpio_keys_ovl.path+'/__overlay__/pinctrl/btns/btn-pins-vol-overlay'
    keys_path = gpio_keys_ovl.path+'/__overlay__/gpio-keys-overlay'

    pullup = 0xffffffff
    overlay.set_property('rockchip,pins', vol_up_pin[0:3] + [pullup] + vol_dn_pin[0:3] + [pullup], path=pins_path)
    pins_phandle = overlay.add_label('overlay_btns')
    overlay.set_property('phandle', pins_phandle, path=pins_path)
    add_fixup(overlay, 'pcfg_pull_up', pins_path+':rockchip,pins:12')
    add_fixup(overlay, 'pcfg_pull_up', pins_path+':rockchip,pins:28')

    overlay.set_property('compatible', 'gpio-keys', path=keys_path)
    overlay.set_property('autorepeat', None, path=keys_path)
    overlay.set_property('pinctrl-0', pins_phandle, path=keys_path)
    add_local_fixup(overlay, keys_path, 'pinctrl-0')
    overlay.set_property('pinctrl-names', 'default', path=keys_path)

    overlay.set_property('gpios', [gpio_phandle, vol_up[1], vol_up[2]], path=keys_path+'/button-vol-up')
    overlay.set_property('label', "VOLUMEUP", path=keys_path+'/button-vol-up')
    overlay.set_property('linux,code', 0x73, path=keys_path+'/button-vol-up')
    add_fixup(overlay, gpio_sym, keys_path+'/button-vol-up:gpios:0')

    overlay.set_property('gpios', [gpio_phandle, vol_dn[1], vol_dn[2]], path=keys_path+'/button-vol-down')
    overlay.set_property('label', "VOLUMEDOWN", path=keys_path+'/button-vol-down')
    overlay.set_property('linux,code', 0x72, path=keys_path+'/button-vol-down')
    add_fixup(overlay, gpio_sym, keys_path+'/button-vol-down:gpios:0')


def switch_joypad_to_mymini(overlay, jp_ovl):
    # My mini has separate ADC channels for axis, so we need another driver
    jp_ovl.set_property('compatible', "archr-joypad")
    jp_ovl.set_property('io-channel-names', ["key-RY", "key-RX", "key-LY", "key-LX"])
    jp_ovl.set_property('io-channels', [0xffffffff, 3, 0xffffffff, 3, 0xffffffff, 2, 0xffffffff, 1])
    add_fixup(overlay, 'saradc', jp_ovl.path+'/__overlay__:io-channels:0')
    add_fixup(overlay, 'saradc', jp_ovl.path+'/__overlay__:io-channels:8')
    add_fixup(overlay, 'saradc', jp_ovl.path+'/__overlay__:io-channels:16')
    add_fixup(overlay, 'saradc', jp_ovl.path+'/__overlay__:io-channels:24')
    jp_ovl.set_property('button-adc-scale', 2)
    jp_ovl.set_property('button-adc-deadzone', 216)
    jp_ovl.set_property('button-adc-fuzz', 54)
    jp_ovl.set_property('button-adc-flat', 54)
    jp_ovl.set_property('abs_x-p-tuning', 180)
    jp_ovl.set_property('abs_x-n-tuning', 180)
    jp_ovl.set_property('abs_y-p-tuning', 180)
    jp_ovl.set_property('abs_y-n-tuning', 180)
    jp_ovl.set_property('abs_rx-p-tuning', 0)
    jp_ovl.set_property('abs_rx-n-tuning', 0)
    jp_ovl.set_property('abs_ry-p-tuning', 0)
    jp_ovl.set_property('abs_ry-n-tuning', 0)
    jp_ovl.set_property('poll-interval', 10)


# Every ArchR base has A on sw5 (BTN_EAST) and B on sw6 (BTN_SOUTH). Some
# boards wire the two the other way round (issue #52), and their stock DTB
# cannot tell: clones list the button pins in key-gpios, whose order lives
# in the closed vendor driver. So the user picks it (ABs).
_BTN_SOUTH, _BTN_EAST = 0x130, 0x131


# The pad's identity is what SDL keys its mapping on. The R36S base driver
# (odroidgo3-joypad) hardcodes vendor 1; the clone base runs
# archr-singleadc-joypad, which reads joypad-vendor and defaults to 0, and the
# eeclone DTB shipped without it. Vendor 0 makes SDL build a name GUID that no
# gamecontrollerdb line knew, so it guessed a = BTN_SOUTH: on every clone
# (the G80CA-MB v1.2 among them) B confirmed and A went back in the launcher
# and in SDL programs, while RetroArch, matched by name, was right. Writing it
# here also fixes images whose eeclone DTB predates the fix.
_R36S_PAD_VENDOR = 0x0001


def clone_pad_identity(overlay, jp_ovl, args):
    root = jp_ovl.path + '/__overlay__'
    overlay.set_property('joypad-vendor', _R36S_PAD_VENDOR, path=root)
    args['logger'].info(f"joypad-vendor={_R36S_PAD_VENDOR} (the R36S pad identity) on {root}")


def swap_a_b(overlay, jp_ovl, args):
    root = jp_ovl.path + '/__overlay__'
    a, b = ('a', 'b') if boots_rgb10x(args) else ('sw5', 'sw6')
    overlay.set_property('linux,code', _BTN_SOUTH, path=root + '/' + a)
    overlay.set_property('linux,code', _BTN_EAST, path=root + '/' + b)
    args['logger'].info(f"A and B swapped on {root}")


def hold_panel_stbyb(dt, symbols, overlay, panel, args):
    """Soysauce Y3506 V06 (2026-01) has a new panel controller with a
    standby pin (STBYB, low = asleep) that its kernel drives high.
    generic-dsi knows no such pin and it stays low: black screen. A
    gpio-hog on its bank holds it out of standby from the moment the bank
    registers, before the panel probes."""
    if not panel.exist_property('stbyb-gpios'):
        return
    try:
        stbyb = panel.get_property('stbyb-gpios').data
        gpio_path = resolve_phandle(dt, stbyb[0])
        gpio_sym = next(p.name for p in symbols.props if p.value == gpio_path)
    except Exception:
        args['logger'].warning("panel stbyb-gpios: controller not found, pin left as is")
        return
    hog_path = add_overlay(overlay, '&' + gpio_sym).path + '/__overlay__/panel-stbyb'
    # Standby off: the value the stock kernel sets, with its flags.
    overlay.set_property('gpio-hog', None, path=hog_path)
    overlay.set_property('gpios', [stbyb[1], stbyb[2]], path=hog_path)
    overlay.set_property('output-high', None, path=hog_path)
    overlay.set_property('line-name', 'panel-stbyb', path=hog_path)
    args['logger'].info(f"panel stbyb-gpios {gpio_sym} pin={stbyb[1]} held out of standby (gpio-hog)")


def copy_gpio_prop(dt, symbols, overlay, src_node, prop_name, ovl_target_path):
    """Propagate a *-gpios property from `src_node` (vendor DTB) into the
    overlay at `ovl_target_path`, attaching the correct __fixup__ so the
    bootloader resolves the phandle against the live base DTB.

    Returns True on success, False if the property is absent or the
    referenced controller cannot be resolved. Logs nothing : caller can
    decide whether to warn.
    """
    if not src_node.exist_property(prop_name):
        return False
    try:
        data = src_node.get_property(prop_name).data
    except Exception:
        return False
    if not data or len(data) < 3:
        return False
    try:
        gpio_path = resolve_phandle(dt, data[0])
        gpio_sym = next(p.name for p in symbols.props if p.value == gpio_path)
    except (StopIteration, Exception):
        return False
    overlay.set_property(prop_name, [0xffffffff, data[1], data[2]],
                         path=ovl_target_path)
    add_fixup(overlay, gpio_sym, ovl_target_path + ':' + prop_name + ':0')
    return True


# Every stock odroidgo3-joypad but batch 2551 sends TRIGGER_HAPPY1 from sw19
# and TRIGGER_HAPPY5 from sw13, and our bases put SELECT on sw19 and FN on
# sw13. Batch 2551 (the V05 2551 and the factory DTB of #44) swaps the two
# nodes, wire and code together, so the wire of each code is the same as
# everywhere else: copying by node name put SELECT on the FN wire.
_TH1, _TH5 = 0x2c0, 0x2c4


def _select_fn_swapped(jp):
    """{'sw13': 'sw19', 'sw19': 'sw13'} when the stock DTB carries the
    2551 swap, else {}."""
    def code(name):
        node = next((n for n in jp.nodes if n.name == name), None)
        prop = node.get_property('linux,code') if node is not None else None
        return prop.value if prop is not None else None
    if code('sw19') == _TH5 and code('sw13') == _TH1:
        return {'sw13': 'sw19', 'sw19': 'sw13'}
    return {}


# The RGB10X base (retrogame_joypad_s2_f1.dtsi) names its buttons by
# function. Our sw names follow the R36S base, the same function on every
# ArchR base; this table goes by linux,code (tests check it against both
# bases). A stock sw node outside it is left out: an overlay node the base
# does not have becomes a button without linux,code, and one such child
# fails the whole joypad probe with -EINVAL (issue #88).
_SW_TO_RETROGAME = {
    'sw1': 'up', 'sw2': 'down', 'sw3': 'left', 'sw4': 'right',
    'sw5': 'a', 'sw6': 'b', 'sw7': 'y', 'sw8': 'x',
    'sw11': 'thumbl', 'sw12': 'thumbr', 'sw13': 'mode',
    'sw15': 'tl', 'sw16': 'tr',
    'sw19': 'select', 'sw20': 'tr2', 'sw21': 'tl2', 'sw22': 'start',
}


def extract_joypad_wiring(dt, overlay, jp_ovl, args, symbols):
    """Propagate vendor-specific joypad wiring to the overlay:
      * amux-a-gpios, amux-b-gpios, amux-en-gpios  (root joypad node)
      * gpios on each swN child (per-button)
      * button-adc-{deadzone,fuzz,flat} when vendor differs from defaults

    These vary per board family: clone uses pins 16/15/11, original
    uses 11/8/13, soysauce uses 13/12/17. The button GPIOs vary even
    more (different banks). Without this propagation the merged DTB
    keeps our base's "original" wiring and clone/soysauce hardware
    boots with all buttons mapped to wrong pins.
    """
    try:
        jp = dt.get_node('/odroidgo3-joypad')
    except Exception:
        return

    ovl_root = jp_ovl.path + '/__overlay__'

    # amux selectors
    for prop in ('amux-a-gpios', 'amux-b-gpios', 'amux-en-gpios'):
        if copy_gpio_prop(dt, symbols, overlay, jp, prop, ovl_root):
            data = jp.get_property(prop).data
            args['logger'].info(f"{prop} pin={data[1]} flags={data[2]} on {ovl_root}")

    # per-button gpios (sw1..sw22 etc.)
    swapped = _select_fn_swapped(jp)
    if swapped:
        args['logger'].info("sw13/sw19 swapped in the stock DTB (batch 2551): "
                            "SELECT and FN follow the stock linux,code")
    button_count = 0
    rgb10x = boots_rgb10x(args)
    for sw_node in jp.nodes:
        name = sw_node.name
        if not name.startswith('sw'):
            continue
        name = swapped.get(name, name)
        if rgb10x:
            if name not in _SW_TO_RETROGAME:
                args['logger'].warning(f"joypad {name}: no such button on the RGB10X base, left out")
                continue
            name = _SW_TO_RETROGAME[name]
        target = ovl_root + '/' + name
        if copy_gpio_prop(dt, symbols, overlay, sw_node, 'gpios', target):
            button_count += 1
    if button_count:
        args['logger'].info(f"propagated {button_count} per-button gpios on {ovl_root}")

    # button-adc tunings : only emit override if vendor differs from
    # the default our base ships. Saves overlay size for the common case.
    BUTTON_ADC_DEFAULTS = {
        'button-adc-deadzone': 96,
        'button-adc-fuzz':     48,
        'button-adc-flat':     48,
    }
    for prop, default in BUTTON_ADC_DEFAULTS.items():
        if not jp.exist_property(prop):
            continue
        val = jp.get_property(prop).value
        if val != default:
            overlay.set_property(prop, val, path=ovl_root)
            args['logger'].info(f"{prop}={val} (vendor differs from default {default})")

    # rumble-gpio: some clone boards (R36S V20 2025-05-18 batch, GR36)
    # expose a dedicated GPIO that gates the rumble motor : without
    # propagating it the motor sits in its default state, which on
    # those boards is "on" (= constant vibration). The audit across
    # 44 vendor DTBs flagged this in Tier 3; we handle it explicitly
    # here so the overlay carries the right pin and the bootloader
    # phandle fixup resolves against our GPIO controller.
    if copy_gpio_prop(dt, symbols, overlay, jp, 'rumble-gpio', ovl_root):
        data = jp.get_property('rumble-gpio').data
        args['logger'].info(f"rumble-gpio pin={data[1]} flags={data[2]} on {ovl_root}")


# ---------- Tier 3: auto-discovery of custom vendor properties --------------
#
# Some vendor BSPs ship board-specific properties we never planned for
# (rumble-direction-fix, special-button-quirk, custom-trigger-mode, ...).
# The "extract every known prop" approach leaves those on the cutting
# room floor. Tier 3 walks the vendor tree, identifies anything we don't
# already handle, and propagates it to the overlay : with logging so
# the user knows exactly which non-standard props came along.

# Props we ALREADY handle via dedicated extraction logic above; don't
# touch them in the auto-discovery pass.
_KNOWN_PANEL_PROPS = frozenset({
    'compatible', 'reg', 'phandle', 'linux,phandle', 'status',
    'panel_description', 'panel-init-sequence', 'panel-exit-sequence',
    'display-timings', 'rotation',
    'dsi,format', 'dsi,lanes', 'dsi,flags', 'dsi,burst-mode', 'dsi,sync-mode',
    'prepare-delay-ms', 'reset-delay-ms', 'init-delay-ms',
    'enable-delay-ms', 'disable-delay-ms', 'unprepare-delay-ms',
    'width-mm', 'height-mm', 'bus-format', 'bpc',
    'reset-gpios', 'enable-gpios', 'stbyb-gpios',
    'led-red-gpios', 'led-green-gpios',
    'led-blue1-gpios', 'led-blue2-gpios',
    'iovcc-supply', 'vdd-supply', 'vsp-supply', 'vsn-supply',
    'vcc-supply', 'power-supply', 'backlight', 'backlight-supply',
})

_KNOWN_JOYPAD_PROPS = frozenset({
    'compatible', 'reg', 'phandle', 'linux,phandle', 'status',
    'pinctrl-names', 'pinctrl-0', 'pinctrl-1',
    'io-channel-names', 'io-channels',
    'amux-count', 'amux-channel-mapping',
    'amux-a-gpios', 'amux-b-gpios', 'amux-en-gpios',
    'button-adc-deadzone', 'button-adc-fuzz', 'button-adc-flat',
    'button-adc-scale', 'button-adc-tuned-scale',
    'abs_x-p-tuning', 'abs_x-n-tuning', 'abs_y-p-tuning', 'abs_y-n-tuning',
    'abs_rx-p-tuning', 'abs_rx-n-tuning', 'abs_ry-p-tuning', 'abs_ry-n-tuning',
    'abs-x-p-tuned-val', 'abs-x-n-tuned-val',
    'abs-y-p-tuned-val', 'abs-y-n-tuned-val',
    'abs-rx-p-tuned-val', 'abs-rx-n-tuned-val',
    'abs-ry-p-tuned-val', 'abs-ry-n-tuned-val',
    'abs-left-first', 'poll-interval',
    'invert-absx', 'invert-absy', 'invert-absrx', 'invert-absry',
    'swap-absxy', 'swap-absrxy', 'vendor-direction',
    'rumble-boost-weak', 'rumble-boost-strong',
    'rumble-gpio',
    'pwms', 'pwm-names',
    'key-gpios',
})

_KNOWN_SW_PROPS = frozenset({
    'gpios', 'phandle', 'linux,phandle',
    'amux-channel',
})

# Props that must NEVER be propagated from vendor, even if discovered.
# Either userspace expects our specific value (joypad-name, linux,code)
# or our base intentionally diverges (regulator ranges for OC).
_BLACKLIST = frozenset({
    'joypad-name', 'joypad-product', 'joypad-revision',
    'joypad-vendor', 'joypad-bustype',
    'linux,code', 'label',
    'regulator-min-microvolt', 'regulator-max-microvolt',
    'regulator-ramp-delay', 'regulator-initial-mode',
    'regulator-always-on', 'regulator-boot-on',
})


def _prop_is_phandle_array(prop):
    """Heuristic: PropWords with values that look like phandles (small
    positive integers, multiple entries). Without knowing the exact
    layout (#xxx-cells) we can't remap; skip these and let the user
    add manual support if needed."""
    if not isinstance(prop, fdt.PropWords):
        return False
    # Common phandle arrays have 2-4 cells per entry; single-cell
    # numerics (delays, sizes) are safe to copy.
    if len(prop.data) <= 1:
        return False
    # If every value is small (< 0x1000), it's likely a numeric tuning
    # array; if any is "large" (>= 0x10), it's likely a phandle. Soft
    # rule but works for the props we've seen in the wild.
    return any(v >= 0x10 for v in prop.data)


def _set_prop_on_overlay(overlay, prop, ovl_target_path):
    """Copy a Property to the overlay tree at the given path. Handles
    the three concrete subclasses of fdt.Property we care about."""
    if isinstance(prop, fdt.PropStrings):
        overlay.set_property(prop.name, prop.data, path=ovl_target_path)
    elif isinstance(prop, fdt.PropWords):
        overlay.set_property(prop.name, prop.data, path=ovl_target_path)
    elif isinstance(prop, fdt.PropBytes):
        overlay.set_property(prop.name, bytes(prop.data), path=ovl_target_path)
    elif isinstance(prop, fdt.Property):
        # The base fdt.Property (no .data / .value) is an empty boolean
        # property: regulator-always-on, enable-active-high, disable-wp...
        # The PropWords/Strings/Bytes subclasses are handled above, so this
        # branch only catches true booleans. Emit None for the canonical
        # empty form. (Previously these were dropped silently.)
        overlay.set_property(prop.name, None, path=ovl_target_path)
    else:
        # Unknown type : skip rather than crash
        return False
    return True


def auto_discover_custom(dt, overlay, panel_ovl, jp_ovl, args):
    """Walk panel + joypad + sw* subnodes in the vendor DTB. Any prop
    not in our known/handled set and not blacklisted gets propagated
    to the overlay. Phandle arrays are skipped (would need remap that
    we don't have layout info for). Logs each discovery."""
    discoveries = []

    def _visit(node, known_set, ovl_target_path, scope_label):
        for p in node.props:
            if p.name in known_set or p.name in _BLACKLIST:
                continue
            if _prop_is_phandle_array(p):
                args['logger'].info(
                    f"auto-discovery: skip {scope_label}/{p.name} "
                    f"(phandle array, layout unknown)")
                continue
            if _set_prop_on_overlay(overlay, p, ovl_target_path):
                val = p.value if hasattr(p, 'value') else '<binary>'
                discoveries.append((scope_label, p.name, val))

    # Panel
    try:
        panel = dt.get_node('/dsi@ff450000/panel@0')
        panel_ovl_path = panel_ovl.path + '/__overlay__/dsi@ff450000/panel@0'
        _visit(panel, _KNOWN_PANEL_PROPS, panel_ovl_path, 'panel')
    except Exception:
        pass

    # Joypad root
    try:
        jp = dt.get_node('/odroidgo3-joypad')
        jp_ovl_path = jp_ovl.path + '/__overlay__'
        _visit(jp, _KNOWN_JOYPAD_PROPS, jp_ovl_path, 'joypad')
        # And each sw* subnode
        for sw in jp.nodes:
            if not sw.name.startswith('sw'):
                continue
            _visit(sw, _KNOWN_SW_PROPS, jp_ovl_path + '/' + sw.name,
                   f'joypad/{sw.name}')
    except Exception:
        pass

    if discoveries:
        args['logger'].info(
            f"auto-discovery: propagated {len(discoveries)} custom vendor props")
        for scope, name, val in discoveries:
            args['logger'].info(f"  custom: {scope}/{name} = {val!r}")
    return discoveries


# ============================================================================
# Tier 4: ANTI-GAP MIRROR
# ----------------------------------------------------------------------------
# Treat the overlay as a LEGO piece that has to click into our base DTB
# with zero play. The base DTB (rk3326-gameconsole-{r36s,eeclone,soysauce}.dtb)
# is the receptacle, full of labels (&joypad, &panel, &rk817_sound, …) that
# the user's vendor DTB has to fill. The previous passes (panel desc, audio
# block, joypad wiring, auto-discover) handle the common cases, but they all
# work top-down from the *vendor* tree without ever consulting our base. That
# leaves a class of gaps where:
#
#   * the vendor has a property that our base also has but with a different
#     value, and we silently keep the base value;
#   * the vendor has a sub-tuple in a phandle array that matters (e.g. the
#     non-controller cells of a *-gpios triple) and we propagated only the
#     leading phandle;
#   * a sibling node the base depends on (battery, charger, regulator
#     ranges) ships values divergent from what the panel/joypad config
#     implies.
#
# The mirror pass loads the base DTB, walks a slot table that lists every
# point the overlay can legitimately reach into, and for each slot:
#
#   1. fetches the same path/property in the user DTB,
#   2. compares against the base value,
#   3. if they differ AND the previous passes haven't already written that
#      property into the overlay, emits a precise patch : phandles routed
#      through the base's __symbols__ so the bootloader fixup resolves to
#      the right controller.
#
# Each comparison ends up in the log as one of:
#   gap[CLOSED]      vendor differs, overlay now mirrors it
#   gap[ALREADY-SET] previous pass already wrote it, mirror skipped
#   gap[SAME]        base already matches vendor, no patch needed
#   gap[NO-VENDOR]   vendor DTB lacks this property, base keeps default
#   gap[NO-FIXUP]    can't resolve phandle to a base label, patch skipped
# ============================================================================

# Where to find the base DTBs. In the browser the Pyodide bootstrap writes
# them to /archr-bases in its virtual FS. The offline bundle ships them next
# to this file instead, for users who cannot reach the site well enough to
# pull an 8 MB WASM runtime. ARCHR_BASE_DTB_DIR in the environment overrides
# both.
def _default_base_dtb_dir():
    from_env = os.environ.get('ARCHR_BASE_DTB_DIR')
    if from_env:
        return from_env
    try:
        here = os.path.dirname(os.path.abspath(__file__))
    except NameError:
        # Pyodide evaluates this as a string, so there is no __file__.
        return '/archr-bases'
    alongside = os.path.join(here, 'archr-bases')
    return alongside if os.path.isdir(alongside) else '/archr-bases'


ARCHR_BASE_DTB_DIR = _default_base_dtb_dir()
ARCHR_BASE_DTBS = {
    'orig':     'rk3326-gameconsole-r36s.dtb',
    'clone':    'rk3326-gameconsole-eeclone.dtb',
    'soysauce': 'rk3326-gameconsole-soysauce.dtb',
    'rgb10x':   'rk3326-powkiddy-rgb10x.dtb',
}


# The RGB10X base keeps the RGB10X pack's OCV table, which on the R36H says
# 80 % at a 3.89 V rest where its pack measures 57 % (issue #88). The rk817
# driver re-seeds its counter from that table, so the percentage jumped up in
# the middle of a discharge and fell fast at the end. This is the curve
# measured on one R36H: 34 discharge segments, rest voltage corrected with
# 0.15 ohm, 2428 mAh counted by current.
R36H_OCV_TABLE = [4190000, 100, 4090000, 95, 4068000, 90, 4046000, 85,
                  4024000, 80, 4002000, 75, 3976000, 70, 3944000, 65,
                  3914000, 60, 3874000, 55, 3848000, 50, 3830000, 45,
                  3804000, 40, 3776000, 35, 3736000, 30, 3688000, 25,
                  3644000, 20, 3600000, 15, 3556000, 10, 3516000, 5,
                  3470000, 0]
R36H_INTERNAL_RESISTANCE = 150000


def r36h_battery(overlay, args):
    """B10X: the R36H pack's OCV table and internal resistance on /battery."""
    if not boots_rgb10x(args):
        return
    bat = add_overlay(overlay, '/battery')
    bat.set_property('ocv-capacity-table-0', R36H_OCV_TABLE)
    bat.set_property('factory-internal-resistance-micro-ohms', R36H_INTERNAL_RESISTANCE)
    args['logger'].info("battery: R36H OCV table (measured, issue #88) over the RGB10X one")


def boots_rgb10x(args):
    """B10X: the console boots rk3326-powkiddy-rgb10x.dtb. The clone
    image's boot.scr loads it for a hwid ADC of 140-190, which is where the
    R36H (board HL-R36H-V21, ADC 165-166, issue #88) reads; the kernel then
    says `Machine model: Powkiddy RGB10X`. That base names its buttons up,
    a, b..., has a single sound card (rk817-sound) and its own pad identity,
    so the overlay is built for it instead of the eeclone base."""
    return 'B10X' in args.get('flags', [])


def load_base_dtb(args):
    """Pick the base DTB that matches the SUBDEVICE the user selected and
    return the parsed FDT. Returns None on miss so the caller can degrade
    to the pre-Tier-4 behaviour (everything still works, just without the
    mirror pass)."""
    flags = args.get('flags', [])
    if 'B10X' in flags:
        key = 'rgb10x'
    elif 'SDCLONE' in flags:
        key = 'clone'
    elif 'SDORIG' in flags:
        # Soysauce variant is dispatched by generator.sh as SDORIG-NAm.
        key = 'soysauce' if 'NAm' in flags else 'orig'
    else:
        return None
    path = ARCHR_BASE_DTB_DIR + '/' + ARCHR_BASE_DTBS[key]
    try:
        with open(path, 'rb') as f:
            base = fdt.parse_dtb(f.read())
        args['logger'].info(f"anti-gap: loaded base {ARCHR_BASE_DTBS[key]}")
        return base
    except Exception as e:
        args['logger'].info(f"anti-gap: base not available ({e}), skipping mirror pass")
        return None


def _node_or_none(dt, path):
    try:
        return dt.get_node(path)
    except Exception:
        return None


def _prop_or_none(node, name):
    try:
        return node.get_property(name) if node else None
    except Exception:
        return None


# Audio options a known board needs, pre-selected by the page and by the
# offline front end when the stock DTB is loaded; the owner can still
# change them before generating. Keyed on the stock DTB's own name (model
# or compatible), never on the audio wiring alone: the R36S-V12 clone of
# issue #35 has the same codec gate (use-ext-amplifier, spk-ctl-gpios
# GPIO3_A7) and the same hp-det line and does not need these options.
# 'hpdet' is the stock headphone-detect line the choice was confirmed
# with; a board of the same name wired another way gets no preset.
# 'flags' may also name CCK (continuous DSI clock, issue #136): the page
# and the offline front end pre-select it like the audio options.
#
# XiFan RF35H (Arch-R#128): with HPi alone, no SRs, the speaker and the
# headphones both play and switch on plug. SRs leaves GPIO3_A7 claimed
# twice (speaker silent); without HPi the sound stays on the headphones.
BOARD_AUDIO_DEFAULTS = [
    {
        'board': 'XiFan RF35H',
        'issue': 128,
        'model': 'XiFan RF35H',
        'compatible': 'rockchip,rk3326-rf35h-linux',
        'hpdet': ('gpio2', 22, 1),
        'flags': {'HPi': True, 'SRs': False, 'AMP': False},
    },
]


def board_defaults(dtb_data):
    """The BOARD_AUDIO_DEFAULTS entry for a stock DTB, as
    {'board', 'issue', 'flags'}, or None (unknown board, or not a DTB).
    Only ever narrows to a listed board; every other board keeps the
    plain defaults."""
    try:
        dt = fdt.parse_dtb(dtb_data)
        root = dt.get_node('/')
    except Exception:
        return None
    model = _prop_or_none(root, 'model')
    model = model.value if isinstance(model, fdt.PropStrings) else None
    compat = _prop_or_none(root, 'compatible')
    compat = list(compat.data) if isinstance(compat, fdt.PropStrings) else []
    symbols = _node_or_none(dt, '/__symbols__')
    hpdet = None
    if symbols is not None:
        for path, name in _HPDET_SOURCES:
            node = _node_or_none(dt, path)
            if _prop_or_none(node, name) is not None:
                hpdet = _gpio_prop_signature(dt, symbols, node, name)
                break
    for entry in BOARD_AUDIO_DEFAULTS:
        if model != entry['model'] and entry['compatible'] not in compat:
            continue
        if hpdet != entry['hpdet']:
            continue
        return {'board': entry['board'], 'issue': entry['issue'],
                'flags': dict(entry['flags'])}
    return None


def _prop_payload(prop):
    """Return a normalised payload tuple so we can compare PropWords,
    PropStrings and PropBytes apples-to-apples. None means "absent"."""
    if prop is None:
        return None
    if isinstance(prop, fdt.PropWords):
        return ('w', tuple(prop.data))
    if isinstance(prop, fdt.PropStrings):
        return ('s', tuple(prop.data))
    if isinstance(prop, fdt.PropBytes):
        return ('b', bytes(prop.data))
    # Boolean / empty
    return ('e',)


def _overlay_already_has(overlay, ovl_target_path, prop_name):
    """True if a previous pass already wrote this property to the overlay
    at the target path. Avoids us stomping on hand-tuned writes from the
    audio / joypad / panel blocks above."""
    if not overlay.exist_node(ovl_target_path):
        return False
    node = overlay.get_node(ovl_target_path)
    for p in node.props:
        if p.name == prop_name:
            return True
    return False


def _vendor_gpio_to_overlay(user_dt, user_symbols, base_symbols,
                            overlay, src_node, prop_name,
                            ovl_target_path, log_prefix, args,
                            dest_name=None, flags=None):
    """Mirror a `*-gpios` triple from the user's vendor DTB onto the
    overlay, routing the phandle through the base DTB's __symbols__ so
    the fixup target is a label our base actually defines (not the
    vendor's). dest_name lets the overlay property differ from the
    vendor source name (legacy vendor nodes spell the same wire with a
    different property, e.g. /rk_headset `headset_gpio` vs the base's
    `simple-audio-card,hp-det-gpio`). flags replaces the vendor's flags
    cell when given. Returns True on success."""
    if dest_name is None:
        dest_name = prop_name
    prop = _prop_or_none(src_node, prop_name)
    if prop is None or not isinstance(prop, fdt.PropWords):
        return False
    data = list(prop.data)
    if len(data) < 3:
        return False
    try:
        gpio_path = resolve_phandle(user_dt, data[0])
        # Find the symbol name in the vendor tree first.
        vendor_sym = next(p.name for p in user_symbols.props if p.value == gpio_path)
    except Exception:
        args['logger'].info(f"gap[NO-FIXUP] {log_prefix}/{prop_name}: vendor phandle unresolved")
        return False
    # Now verify our base also exports that symbol. If it doesn't, the
    # bootloader has no label to bind to.
    if base_symbols is not None:
        base_has = any(p.name == vendor_sym for p in base_symbols.props)
        if not base_has:
            args['logger'].info(
                f"gap[NO-FIXUP] {log_prefix}/{prop_name}: base lacks symbol '{vendor_sym}'")
            return False
    overlay.set_property(dest_name,
                         [0xffffffff, data[1], data[2] if flags is None else flags],
                         path=ovl_target_path)
    add_fixup(overlay, vendor_sym, ovl_target_path + ':' + dest_name + ':0')
    return True


# Each entry: (slot_label, base_path, user_path, overlay_target_factory,
#              props_spec).
#
# overlay_target_factory(overlay, ctx) returns the overlay node path. It
# receives the already-allocated panel_ovl / jp_ovl so the slot writes into
# the existing fragment instead of opening a new one : that keeps the final
# DTBO small and avoids duplicate fragment confusion.
#
# props_spec is a list of (prop_name, kind) where kind ∈
#   'gpio'    : *-gpios triple, phandle remapped via __symbols__
#   'words'   : plain numeric array, copy verbatim
#   'string'  : string property, copy verbatim
#   'bool'    : empty boolean property (e.g. `autorepeat`)

# ============================================================================
# Divergences: where the ArchR base and the stock DTB disagree
# ----------------------------------------------------------------------------
# Every mirror pass below asks `_use_vendor` before writing the stock
# value over the base. Each divergence is recorded in args['divergences']
# (key, what it is, both values) so the site can list them and let the
# user keep either side; args['keep_base'] holds the keys the user wants
# left on the ArchR value. Without a choice the stock value wins, as it
# always did: the stock DTB describes the real board.
# ============================================================================

def _pin_name(pin):
    """GPIO pin number within a bank as Rockchip names it: 11 -> B3."""
    try:
        return 'ABCD'[pin // 8] + str(pin % 8)
    except (TypeError, IndexError):
        return str(pin)


def _describe_gpio(sig):
    """('gpio0', 11, 1) -> 'GPIO0_B3, active low'."""
    if sig is None:
        return None
    sym, pin, flags = sig
    level = 'active low' if flags & 1 else 'active high'
    return f"{str(sym).upper()}_{_pin_name(pin)}, {level}"


def _describe_words(prop):
    if prop is None:
        return None
    data = list(getattr(prop, 'data', []) or [])
    return ' '.join(str(v) for v in data) if data else '(set)'


def _use_vendor(args, key, what, base_value, vendor_value):
    """Record a divergence and say whether the stock value goes in."""
    entry = {
        'key': key,
        'what': what,
        'base': base_value if base_value is not None else '(not set)',
        'vendor': vendor_value if vendor_value is not None else '(not set)',
    }
    if key == 'cpu-opp' and args.get('cpu_suggest'):
        entry['suggest'] = args['cpu_suggest']
    args.setdefault('divergences', []).append(entry)
    if key in args.get('keep_base', ()):
        args['logger'].info(f"gap[KEPT-BASE] {key}: the ArchR value stays, as chosen")
        return False
    return True


# What each mirrored property is, in words the generator page shows.
_DIVERGENCE_WHAT = {
    'reset-gpios': 'Panel reset pin',
    'enable-gpios': 'Panel enable pin',
    'led-red-gpios': 'Red LED pin',
    'led-green-gpios': 'Green LED pin',
    'led-blue1-gpios': 'Blue LED pin',
    'led-blue2-gpios': 'Second blue LED pin',
    'bus-format': 'Panel bus format',
    'bpc': 'Panel bits per colour',
    'amux-a-gpios': 'Analog mux pin A',
    'amux-b-gpios': 'Analog mux pin B',
    'amux-en-gpios': 'Analog mux enable pin',
    'rumble-gpio': 'Rumble motor pin',
    'button-adc-deadzone': 'Stick dead zone',
    'button-adc-fuzz': 'Stick fuzz',
    'button-adc-flat': 'Stick flat zone',
    'button-adc-scale': 'Stick scale',
    'poll-interval': 'Controller poll interval',
    'abs_x-p-tuning': 'Left stick range, X+ side',
    'abs_x-n-tuning': 'Left stick range, X- side',
    'abs_y-p-tuning': 'Left stick range, Y+ side',
    'abs_y-n-tuning': 'Left stick range, Y- side',
    'abs_rx-p-tuning': 'Right stick range, X+ side',
    'abs_rx-n-tuning': 'Right stick range, X- side',
    'abs_ry-p-tuning': 'Right stick range, Y+ side',
    'abs_ry-n-tuning': 'Right stick range, Y- side',
    'spk-ctl-gpios': 'Speaker amplifier pin',
    'sd2-clock': 'Second card slot top speed',
}


_PANEL_GAP_PROPS = [
    # Power / regulators we follow as triples
    ('reset-gpios',     'gpio'),
    ('enable-gpios',    'gpio'),
    # Soysauce LED indicators (Tier 3 already handles these, kept here so
    # the mirror pass logs SAME / ALREADY-SET correctly).
    ('led-red-gpios',   'gpio'),
    ('led-green-gpios', 'gpio'),
    ('led-blue1-gpios', 'gpio'),
    ('led-blue2-gpios', 'gpio'),
    # Tuning words sometimes diverge between vendors:
    ('bus-format',      'words'),
    ('bpc',             'words'),
]

_JOYPAD_GAP_PROPS = [
    ('amux-a-gpios',          'gpio'),
    ('amux-b-gpios',          'gpio'),
    ('amux-en-gpios',         'gpio'),
    ('rumble-gpio',           'gpio'),
    ('button-adc-deadzone',   'words'),
    ('button-adc-fuzz',       'words'),
    ('button-adc-flat',       'words'),
    ('button-adc-scale',      'words'),
    ('poll-interval',         'words'),
    # Stick-tuning words: 8 props, mirrored verbatim if vendor differs.
    ('abs_x-p-tuning',  'words'),
    ('abs_x-n-tuning',  'words'),
    ('abs_y-p-tuning',  'words'),
    ('abs_y-n-tuning',  'words'),
    ('abs_rx-p-tuning', 'words'),
    ('abs_rx-n-tuning', 'words'),
    ('abs_ry-p-tuning', 'words'),
    ('abs_ry-n-tuning', 'words'),
]

# rk817-sound: vendor publishes one variant under /rk817-sound; we have 3
# (rk817-sound, rk817-sound-amplified, rk817-sound-simple, rk817-sound-spko-direct).
# The audio block above picks the active variant; the mirror pass just ensures
# the hp-det-gpio triple landed on whatever variant got status=okay.
_AUDIO_PROBE_PROPS = [
    ('simple-audio-card,hp-det-gpio', 'gpio'),
]

# rk817 codec subnode: the speaker amplifier gate moved between board
# revisions (Soysauce Y3506 V03/V04 publish spk-ctl-gpios, V05 dropped
# it), so the codec slot mirrors it per board instead of trusting the
# base default.
_CODEC_GAP_PROPS = [
    ('spk-ctl-gpios', 'gpio'),
    ('spk-mute-delay-ms', 'words'),
]

# Vendor spellings for the headphone-detect gpio, in lookup order. The
# modern boards put it on the sound card; legacy Rockchip BSP boards
# (Soysauce V03/V04 among them) hang it on a dedicated /rk_headset node
# as headset_gpio. All of them translate to the base card's
# simple-audio-card,hp-det-gpio.
_HPDET_SOURCES = [
    ('/rk817-sound', 'simple-audio-card,hp-det-gpio'),
    ('/rk817-sound', 'hp-det-gpio'),
    ('/rk_headset', 'headset_gpio'),
]
_HPDET_DEST = 'simple-audio-card,hp-det-gpio'


def _gpio_prop_signature(dt, symbols, node, prop_name):
    """(controller_symbol, pin, flags) for a gpio triple, or None. Raw
    phandle numbers differ between trees even when the wire is the same,
    so equality checks must go through the symbol name."""
    prop = _prop_or_none(node, prop_name)
    if prop is None or not isinstance(prop, fdt.PropWords) or len(prop.data) < 3:
        return None
    try:
        path = resolve_phandle(dt, prop.data[0])
        sym = next(p.name for p in symbols.props if p.value == path)
    except Exception:
        return None
    return (sym, prop.data[1], prop.data[2])


def mirror_hpdet(base_dt, user_dt, overlay, ovl_target_path, args):
    """Close the headphone-detect gap for boards whose vendor DTB spells
    the gpio in one of the legacy locations. Compares by controller
    symbol + pin + flags (not raw phandles) so identical wiring logs
    SAME instead of emitting a redundant override. The HPi flag inverts
    the vendor polarity and is always written, so the user's choice shows
    up in the overlay even when it matches the base."""
    user_symbols = _node_or_none(user_dt, '/__symbols__')
    base_symbols = _node_or_none(base_dt, '/__symbols__')
    if user_symbols is None or base_symbols is None:
        return

    src_node = None
    src_prop = None
    for path, name in _HPDET_SOURCES:
        node = _node_or_none(user_dt, path)
        if node is not None and _prop_or_none(node, name) is not None:
            src_node, src_prop = node, name
            break
    if src_node is None:
        args['logger'].info("gap[NO-VENDOR] audio/hp-det: no vendor source "
                            "(rk817-sound or rk_headset), base default kept")
        return

    if _overlay_already_has(overlay, ovl_target_path, _HPDET_DEST):
        args['logger'].info("gap[ALREADY-SET] audio/hp-det: covered by earlier pass")
        return

    base_sig = _gpio_prop_signature(base_dt, base_symbols,
                                    _node_or_none(base_dt, '/rk817-sound'), _HPDET_DEST)
    user_sig = _gpio_prop_signature(user_dt, user_symbols, src_node, src_prop)
    invert = 'HPi' in args['flags']
    if not invert and user_sig is not None and user_sig == base_sig:
        args['logger'].info(f"gap[SAME] audio/hp-det: base already matches vendor "
                            f"({src_prop} on {user_sig[0]} pin {user_sig[1]})")
        return

    # HPi is an explicit choice of its own: only a plain divergence asks.
    if not invert and not _use_vendor(args, 'audio/hp-det', 'Headphone detect pin',
                                      _describe_gpio(base_sig), _describe_gpio(user_sig)):
        return

    flags = None
    if invert:
        flags = list(src_node.get_property(src_prop).data)[2] ^ 1  # GPIO_ACTIVE_LOW
    if _vendor_gpio_to_overlay(user_dt, user_symbols, base_symbols, overlay,
                               src_node, src_prop, ovl_target_path, 'audio', args,
                               dest_name=_HPDET_DEST, flags=flags):
        args['logger'].info(f"gap[CLOSED] audio/hp-det: mirrored vendor {src_prop} into {_HPDET_DEST}"
                            + (" (inverted by HPi)" if invert else ""))


# Clone boards drive their status LEDs from the BSP charger driver, so
# the wiring lives as work_*/charge_* gpio props on the PMIC battery
# node instead of a leds node. Map the two lines our eeclone base
# exposes: the blue power LED (led-1) follows charge_blue_gpio and the
# red charging LED (led-0) follows charge_red_gpio. work_blue_gpio is
# not the power LED: on the issue #52 clone it is GPIO0_B3, which lights
# nothing, while charge_blue_gpio (GPIO0_A0) is the blue LED. Only
# meaningful against the eeclone base; the r36s and soysauce families
# describe their LEDs natively.
_CLONE_LED_MAP = [
    ('charge_blue_gpio', '/gpio-leds/led-1', 'led-1'),
    ('charge_red_gpio', '/gpio-leds/led-0', 'led-0'),
]
_CLONE_BATTERY_PATH = '/i2c@ff180000/pmic@20/battery'


def _root_model(dt):
    prop = _prop_or_none(_node_or_none(dt, '/'), 'model')
    return str(getattr(prop, 'value', '') or '')


def mirror_clone_leds(base_dt, user_dt, overlay, ctx, args):
    """Mirror the clone battery-node LED gpios into the base gpio-leds.
    Several library DTBs circulating in the wild were round-tripped
    through dtc, which renumbers phandles without fixing nonstandard
    gpio props, so the vendor phandle is only trusted when it resolves
    to a real gpio controller; anything else logs BROKEN-VENDOR and
    keeps the base default.
    A vendor DTB with no LED wiring at all (G80CA v1.3 Panel 8) leaves the
    base pins unconfirmed: the overlay marks gpio-leds with
    archr,leds-unverified and archr-leds offers no LED option there."""
    if _root_model(base_dt) != 'R36S Clone':
        return
    leds_ovl = ctx.get('cloneled_ovl_path')
    if leds_ovl is None:
        return
    user_symbols = _node_or_none(user_dt, '/__symbols__')
    base_symbols = _node_or_none(base_dt, '/__symbols__')
    if user_symbols is None or base_symbols is None:
        return

    def unverified(why):
        args['logger'].info(f"gap[NO-VENDOR] leds: {why}; LED options hidden "
                            "(archr,leds-unverified)")
        overlay.set_property('archr,leds-unverified', None, path=leds_ovl)

    batt = _node_or_none(user_dt, _CLONE_BATTERY_PATH)
    if batt is None:
        unverified(f"vendor lacks {_CLONE_BATTERY_PATH}")
        return
    if all(_prop_or_none(batt, src_prop) is None for src_prop, _, _ in _CLONE_LED_MAP):
        unverified("vendor battery node has no LED wiring")

    for src_prop, base_led_path, led_name in _CLONE_LED_MAP:
        vp = _prop_or_none(batt, src_prop)
        if vp is None:
            args['logger'].info(f"gap[NO-VENDOR] leds/{src_prop}: vendor battery node "
                                "has no LED wiring, base default kept")
            continue
        if not isinstance(vp, fdt.PropWords) or len(vp.data) < 3:
            args['logger'].info(f"gap[BROKEN-VENDOR] leds/{src_prop}: unexpected cell "
                                "count, base default kept")
            continue
        try:
            ctrl_path = resolve_phandle(user_dt, vp.data[0])
            ctrl = _node_or_none(user_dt, ctrl_path)
        except Exception:
            ctrl = None
        if ctrl is None or _prop_or_none(ctrl, 'gpio-controller') is None:
            args['logger'].info(f"gap[BROKEN-VENDOR] leds/{src_prop}: phandle does not "
                                "resolve to a gpio controller (dtc round-trip damage), "
                                "base default kept")
            continue

        base_sig = _gpio_prop_signature(base_dt, base_symbols,
                                        _node_or_none(base_dt, base_led_path), 'gpios')
        user_sig = _gpio_prop_signature(user_dt, user_symbols, batt, src_prop)
        if user_sig is not None and user_sig == base_sig:
            args['logger'].info(f"gap[SAME] leds/{src_prop}: base {led_name} already "
                                f"matches vendor ({user_sig[0]} pin {user_sig[1]})")
            continue

        target = leds_ovl + '/' + led_name
        if _overlay_already_has(overlay, target, 'gpios'):
            args['logger'].info(f"gap[ALREADY-SET] leds/{src_prop}: covered by earlier pass")
            continue
        what = 'Blue power LED pin' if 'blue' in src_prop else 'Red charging LED pin'
        if not _use_vendor(args, f"leds/{src_prop}", what,
                           _describe_gpio(base_sig), _describe_gpio(user_sig)):
            continue
        if _vendor_gpio_to_overlay(user_dt, user_symbols, base_symbols, overlay,
                                   batt, src_prop, target, 'leds', args,
                                   dest_name='gpios'):
            args['logger'].info(f"gap[CLOSED] leds/{src_prop}: mirrored vendor battery "
                                f"LED wiring into base {led_name}")


# PMIC interrupt line. The rk817 INT routing moves between boards of the
# same family (Soysauce wires it to GPIO0_A7 while the family base
# listens on GPIO0_B2); with the wrong pin EVERY rk817 interrupt is lost:
# power key, headphone detect, charger plug events and the suspend wake
# source (verified live on hardware: /proc/interrupts stayed at zero
# across button presses).
_PMIC_PATH = '/i2c@ff180000/pmic@20'
_IRQ_TYPE_LEVEL_LOW = 0x08


def mirror_pmic_int(base_dt, user_dt, overlay, ctx, args):
    """Mirror the PMIC interrupt pin from the vendor DTB. The interrupts
    prop carries no phandle (interrupt-parent is inherited from the base
    node), so the override is plain cells; it is only emitted after
    checking the vendor's interrupt-parent really is gpio0, matching what
    the base inherits. The pmic-int pinctrl entry follows so the new pin
    gets its pull-up."""
    pmic_ovl = ctx.get('pmic_ovl_path')
    pins_ovl = ctx.get('pmic_int_pins_ovl_path')
    if pmic_ovl is None or pins_ovl is None:
        return
    user_symbols = _node_or_none(user_dt, '/__symbols__')
    if user_symbols is None:
        return
    user_pmic = _node_or_none(user_dt, _PMIC_PATH)
    if user_pmic is None:
        args['logger'].info(f"gap[NO-VENDOR] pmic-int: vendor lacks {_PMIC_PATH}")
        return
    vp = _prop_or_none(user_pmic, 'interrupts')
    if vp is None or not isinstance(vp, fdt.PropWords) or len(vp.data) < 2:
        args['logger'].info("gap[NO-VENDOR] pmic-int: vendor pmic node has no "
                            "2-cell interrupts prop, base default kept")
        return

    # The override rides on the base's interrupt-parent, so it is only
    # valid when the vendor's parent is the same controller (gpio0).
    par = _prop_or_none(user_pmic, 'interrupt-parent')
    par_sym = None
    if par is not None:
        try:
            par_path = resolve_phandle(user_dt, par.value)
            par_sym = next(p.name for p in user_symbols.props if p.value == par_path)
        except Exception:
            par_sym = None
    if par_sym != 'gpio0':
        args['logger'].info(f"gap[NO-FIXUP] pmic-int: vendor interrupt-parent is "
                            f"{par_sym or 'unresolvable'}, not gpio0; base default kept")
        return

    pin = vp.data[0]
    base_pmic = _node_or_none(base_dt, _PMIC_PATH)
    bp = _prop_or_none(base_pmic, 'interrupts') if base_pmic else None
    if bp is not None and len(bp.data) >= 1 and bp.data[0] == pin:
        args['logger'].info(f"gap[SAME] pmic-int: base already listens on gpio0 pin {pin}")
        return

    # Cross-check against the vendor's own pmic-int pinctrl group when it
    # exists (entries are 4-cell strides; the group may bundle unrelated
    # pins, so only the matching bank-0 entry counts). Informational: the
    # interrupts prop stays authoritative.
    seen_in_pinctrl = False
    for cand in ('pmic_int', 'pmic-int', 'pmic_int_l'):
        pn = _node_or_none(user_dt, '/pinctrl/pmic/' + cand)
        pins = _prop_or_none(pn, 'rockchip,pins') if pn else None
        if pins is None or not isinstance(pins, fdt.PropWords):
            continue
        for off in range(0, len(pins.data) - 3, 4):
            if pins.data[off] == 0 and pins.data[off + 1] == pin:
                seen_in_pinctrl = True
                break
    if not seen_in_pinctrl:
        args['logger'].info(f"pmic-int: vendor pinctrl group does not list gpio0 pin "
                            f"{pin} (or group absent); trusting the interrupts prop")

    if _overlay_already_has(overlay, pmic_ovl, 'interrupts'):
        args['logger'].info("gap[ALREADY-SET] pmic-int: covered by earlier pass")
        return
    base_pin = (f"GPIO0_{_pin_name(bp.data[0])}" if bp is not None and len(bp.data) >= 1
                else None)
    if not _use_vendor(args, 'pmic-int', 'PMIC interrupt pin (power key, charger, '
                       'headphone events)', base_pin, f"GPIO0_{_pin_name(pin)}"):
        return

    flags = vp.data[1] if vp.data[1] in (0x01, 0x02, 0x04, 0x08) else _IRQ_TYPE_LEVEL_LOW
    overlay.set_property('interrupts', [pin, flags], path=pmic_ovl)
    overlay.set_property('rockchip,pins', [0, pin, 0, 0xffffffff], path=pins_ovl)
    add_fixup(overlay, 'pcfg_pull_up', pins_ovl + ':rockchip,pins:12')
    args['logger'].info(f"gap[CLOSED] pmic-int: rk817 interrupt moved to gpio0 pin {pin} "
                        "(pinctrl pull-up follows); every PMIC event depends on this line")


# Built-in Wi-Fi supply. Boards with a soldered USB Wi-Fi chip (R36S V30:
# RTL8188ETV on the dwc2 port) power it from rk817 LDO9, which the vendor
# keeps always-on as "vcc_wifi". The r36s/soysauce bases leave LDO9 without
# constraints, so the kernel switches it off as unused ~30 s after boot and
# the chip drops off the bus. Only a vendor LDO9 named for Wi-Fi is
# mirrored: on other boards the same rail feeds the camera or 1.1/1.5 V
# logic, and the bases decide those on their own.
_WIFI_LDO = '/i2c@ff180000/pmic@20/regulators/LDO_REG9'


def set_wifi_ldo9(overlay, ctx):
    """LDO9 always on at 3.3 V as vcc_wifi (R45H/R46H panel, WL9 flag)."""
    path = ctx['wifi_ldo_ovl_path']
    overlay.set_property('regulator-name', 'vcc_wifi', path=path)
    overlay.set_property('regulator-min-microvolt', [R46H_WIFI_UV], path=path)
    overlay.set_property('regulator-max-microvolt', [R46H_WIFI_UV], path=path)
    overlay.set_property('regulator-always-on', None, path=path)
    overlay.set_property('regulator-boot-on', None, path=path)


def mirror_wifi_ldo(base_dt, user_dt, overlay, ctx, args):
    """Keep the vendor's always-on Wi-Fi LDO on, at the vendor voltage."""
    target = ctx.get('wifi_ldo_ovl_path')
    if target is None:
        return
    ldo = _node_or_none(user_dt, _WIFI_LDO)
    name = _prop_or_none(ldo, 'regulator-name') if ldo else None
    if name is None or 'wifi' not in str(name.value).lower():
        args['logger'].info("gap[NO-VENDOR] wifi-ldo: vendor LDO9 does not feed Wi-Fi")
        return
    if _prop_or_none(ldo, 'regulator-always-on') is None:
        args['logger'].info("gap[NO-FIXUP] wifi-ldo: vendor leaves LDO9 switchable, base default kept")
        return
    uv = [_prop_or_none(ldo, p) for p in ('regulator-min-microvolt', 'regulator-max-microvolt')]
    if any(p is None or not isinstance(p, fdt.PropWords) for p in uv):
        args['logger'].info("gap[BROKEN-VENDOR] wifi-ldo: vendor LDO9 has no voltage, base default kept")
        return
    # SAME only when the base keeps LDO9 on at the vendor voltage: the
    # eeclone base holds it always-on at 1.5 V for another rail.
    base_ldo = _node_or_none(base_dt, _WIFI_LDO)
    base_uv = [_prop_or_none(base_ldo, p) if base_ldo else None
               for p in ('regulator-min-microvolt', 'regulator-max-microvolt')]
    if (base_ldo is not None and _prop_or_none(base_ldo, 'regulator-always-on') is not None
            and all(b is not None and list(b.data) == list(v.data) for b, v in zip(base_uv, uv))):
        args['logger'].info("gap[SAME] wifi-ldo: base already keeps LDO9 on at the vendor voltage")
        return

    if _overlay_already_has(overlay, target, 'regulator-always-on'):
        args['logger'].info("gap[ALREADY-SET] wifi-ldo: covered by earlier pass")
        return
    base_desc = None
    if base_ldo is not None:
        on = 'always on' if _prop_or_none(base_ldo, 'regulator-always-on') is not None else 'switchable'
        volts = (f" at {base_uv[0].data[0]} uV" if base_uv[0] is not None else '')
        base_desc = on + volts
    if not _use_vendor(args, 'wifi-ldo', 'Built-in Wi-Fi power (LDO9)', base_desc,
                       f"always on at {uv[0].data[0]} uV"):
        return
    overlay.set_property('regulator-name', str(name.value), path=target)
    overlay.set_property('regulator-min-microvolt', [uv[0].data[0]], path=target)
    overlay.set_property('regulator-max-microvolt', [uv[1].data[0]], path=target)
    overlay.set_property('regulator-always-on', None, path=target)
    overlay.set_property('regulator-boot-on', None, path=target)
    args['logger'].info(f"gap[CLOSED] wifi-ldo: LDO9 kept on at {uv[0].data[0]} uV "
                        f"like the vendor's {name.value}")


def _cpu_opp_table(dt):
    """The CPU's operating-points-v2 table node, or None."""
    cpu = _node_or_none(dt, '/cpus/cpu@0')
    ref = _prop_or_none(cpu, 'operating-points-v2')
    if ref is None or not isinstance(ref, fdt.PropWords):
        return None
    try:
        return node_by_phandle(dt, ref.data[0])
    except IndexError:
        return None


def _opp_points(table):
    """{hz: node} of the table's enabled OPPs."""
    points = {}
    for node in table.nodes:
        hz = _prop_or_none(node, 'opp-hz')
        status = _prop_or_none(node, 'status')
        if hz is None or not isinstance(hz, fdt.PropWords):
            continue
        if status is not None and str(status.value) not in ('okay', 'ok'):
            continue
        words = list(hz.data)
        points[(words[0] << 32 | words[1]) if len(words) > 1 else words[0]] = node
    return points


def mirror_cpu_opp(base_dt, user_dt, overlay, ctx, args):
    """Keep the CPU at or below the vendor's top speed.

    Some boards of a family ship a stock DTB whose CPU table stops lower
    than ours (Soysauce Y3506 V06: 1296 MHz at 1.35 V, where the base runs
    1416 MHz at the same voltage), and those boards crash when a game
    starts or ends. Base OPPs above the vendor's top go off; the vendor's
    OPPs above the base's highest remaining one come in, at the vendor's
    voltage."""
    root = ctx.get('root_ovl_path')
    if root is None:
        return
    user_table = _cpu_opp_table(user_dt)
    base_table = _cpu_opp_table(base_dt)
    if user_table is None or base_table is None:
        args['logger'].info("gap[NO-VENDOR] cpu-opp: no operating-points-v2 CPU table")
        return
    vendor = _opp_points(user_table)
    base = _opp_points(base_table)
    if not vendor or not base:
        args['logger'].info("gap[NO-VENDOR] cpu-opp: empty CPU table")
        return
    top = max(vendor)
    regular = [hz for hz, n in base.items() if _prop_or_none(n, 'turbo-mode') is None]
    base_top = max(regular or base)
    if 'cpu-safe' in args.get('keep_base', ()):
        _cpu_opp_row(args, base, base_top, top)
        _cpu_opp_safe(base, base_table, root, overlay, args)
        return
    if top == base_top:
        # Still a row on the page: the safe speed is offered on every board.
        _cpu_opp_row(args, base, base_top, top)
        args['logger'].info(f"gap[SAME] cpu-opp: vendor top {top // 1000000} MHz, "
                            f"base top {base_top // 1000000} MHz")
        return
    if top > base_top:
        _cpu_opp_higher(vendor, base, base_table, top, base_top, root, overlay, args)
        return
    drop = sorted(hz for hz in base if hz > top)
    kept_top = max([hz for hz in base if hz <= top] or [0])
    add = sorted(hz for hz in vendor if hz > kept_top)
    for hz in add:
        uv = _prop_or_none(vendor[hz], 'opp-microvolt')
        if uv is None or not isinstance(uv, fdt.PropWords):
            args['logger'].info(f"gap[BROKEN-VENDOR] cpu-opp: {hz // 1000000} MHz has no voltage")
            return
    base_desc = f"up to {base_top // 1000000} MHz"
    if max(base) > base_top:
        base_desc += f" ({max(base) // 1000000} MHz with overclock)"
    use = _use_vendor(args, 'cpu-opp', 'CPU top speed', base_desc,
                      f"up to {top // 1000000} MHz")
    # Opt-in, unlike the other divergences: most boards run the ArchR
    # speed fine, and the slower stock table is for a weak chip (resets,
    # freezes). The page asks, defaulting to ArchR; a caller that passes
    # no choice at all keeps the ArchR speed.
    if 'keep_base' not in args:
        args['logger'].info("gap[OPT-IN] cpu-opp: the ArchR speed stays unless chosen")
        return
    if not use:
        return
    table_path = root + dt_path(base_table)
    for hz in drop:
        overlay.set_property('status', 'disabled', path=table_path + '/' + base[hz].name)
    for hz in add:
        node = f"{table_path}/opp-{hz}"
        overlay.set_property('opp-hz', [hz >> 32, hz & 0xffffffff], path=node)
        overlay.set_property('opp-microvolt',
                             list(vendor[hz].get_property('opp-microvolt').data), path=node)
        lat = _prop_or_none(vendor[hz], 'clock-latency-ns')
        overlay.set_property('clock-latency-ns',
                             [lat.data[0]] if isinstance(lat, fdt.PropWords) else [40000],
                             path=node)
    args['logger'].info(f"gap[CLOSED] cpu-opp: top {top // 1000000} MHz like the vendor "
                        f"(off: {', '.join(str(h // 1000000) for h in drop)} MHz; "
                        f"added: {', '.join(str(h // 1000000) for h in add) or 'none'})")


# The safe processor speed, a third choice beside ArchR and stock: a top of
# 1296 MHz at 1.35 V. An R36S V22 (2024-12-18, rev 2534) froze at 1416 MHz
# even at 1.35 V while its stock table went up to 1512 MHz, so neither table
# protects such a chip; 1296 MHz held three minutes of full load on all four
# cores (2026-11-15).
SAFE_CPU_HZ = 1296000000
SAFE_CPU_UV = 1350000


def _cpu_opp_row(args, base, base_top, top):
    """The CPU row the page shows, recorded once."""
    if any(d['key'] == 'cpu-opp' for d in args.get('divergences', [])):
        return
    base_desc = f"up to {base_top // 1000000} MHz"
    if max(base) > base_top:
        base_desc += f" ({max(base) // 1000000} MHz with overclock)"
    entry = {'key': 'cpu-opp', 'what': 'CPU top speed',
             'base': base_desc, 'vendor': f"up to {top // 1000000} MHz"}
    if args.get('cpu_suggest'):
        entry['suggest'] = args['cpu_suggest']
    args.setdefault('divergences', []).append(entry)


def _cpu_opp_safe(base, base_table, root, overlay, args):
    """Every base OPP above SAFE_CPU_HZ off, SAFE_CPU_HZ itself at SAFE_CPU_UV."""
    table_path = root + dt_path(base_table)
    drop = sorted(hz for hz in base if hz > SAFE_CPU_HZ)
    for hz in drop:
        overlay.set_property('status', 'disabled', path=table_path + '/' + base[hz].name)
    if SAFE_CPU_HZ not in base:
        node = f"{table_path}/opp-{SAFE_CPU_HZ}"
        overlay.set_property('opp-hz', [SAFE_CPU_HZ >> 32, SAFE_CPU_HZ & 0xffffffff], path=node)
        overlay.set_property('opp-microvolt', [SAFE_CPU_UV, SAFE_CPU_UV, SAFE_CPU_UV], path=node)
        overlay.set_property('clock-latency-ns', [40000], path=node)
    args['logger'].info(f"gap[CLOSED] cpu-opp: safe top {SAFE_CPU_HZ // 1000000} MHz "
                        f"(off: {', '.join(str(h // 1000000) for h in drop) or 'none'} MHz)")


def _cpu_opp_higher(vendor, base, base_table, top, base_top, root, overlay, args):
    """The stock table goes higher than the ArchR one (R36S V21: 1512 MHz at
    1.35 V; V30: 1608 MHz), offered on request like the lower case: its
    speeds above the ArchR top come in at the stock voltage. A base OPP at
    the same speed (the 1512 MHz overclock, turbo-mode at 1.40 V) goes off
    and a new node takes its place, since an overlay cannot remove a
    property."""
    add = sorted(hz for hz in vendor if hz > base_top)
    for hz in add:
        uv = _prop_or_none(vendor[hz], 'opp-microvolt')
        if uv is None or not isinstance(uv, fdt.PropWords):
            args['logger'].info(f"gap[BROKEN-VENDOR] cpu-opp: {hz // 1000000} MHz has no voltage")
            return
    base_desc = f"up to {base_top // 1000000} MHz"
    if max(base) > base_top:
        base_desc += f" ({max(base) // 1000000} MHz with overclock)"
    use = _use_vendor(args, 'cpu-opp', 'CPU top speed', base_desc,
                      f"up to {top // 1000000} MHz")
    if 'keep_base' not in args:
        args['logger'].info("gap[OPT-IN] cpu-opp: the ArchR speed stays unless chosen")
        return
    if not use:
        return
    table_path = root + dt_path(base_table)
    replaced = []
    for hz in add:
        name = f"opp-{hz}"
        if hz in base:
            overlay.set_property('status', 'disabled', path=table_path + '/' + base[hz].name)
            name += '-stock'
            replaced.append(str(hz // 1000000))
        node = f"{table_path}/{name}"
        overlay.set_property('opp-hz', [hz >> 32, hz & 0xffffffff], path=node)
        overlay.set_property('opp-microvolt',
                             list(vendor[hz].get_property('opp-microvolt').data), path=node)
        lat = _prop_or_none(vendor[hz], 'clock-latency-ns')
        overlay.set_property('clock-latency-ns',
                             [lat.data[0]] if isinstance(lat, fdt.PropWords) else [40000],
                             path=node)
    args['logger'].info(f"gap[CLOSED] cpu-opp: top {top // 1000000} MHz like the vendor "
                        f"(added: {', '.join(str(h // 1000000) for h in add)} MHz; "
                        f"replaced: {', '.join(replaced) or 'none'})")


def _slot_user_node(user_dt, path):
    return _node_or_none(user_dt, path)


def mirror_slot(base_dt, user_dt, overlay, slot_label, base_path,
                user_path, ovl_target_path, props_spec, args):
    """Compare a single slot of base vs vendor; emit override for each
    property that diverges and the previous pass hasn't already covered.
    Logs every comparison so the user can see exactly which gaps got
    closed (or why one was left open)."""
    user_symbols = _node_or_none(user_dt, '/__symbols__')
    base_symbols = _node_or_none(base_dt, '/__symbols__')
    base_node = _node_or_none(base_dt, base_path)
    user_node = _slot_user_node(user_dt, user_path)
    if user_node is None:
        args['logger'].info(f"gap[NO-VENDOR] {slot_label}: vendor lacks {user_path}")
        return

    for name, kind in props_spec:
        vp = _prop_or_none(user_node, name)
        bp = _prop_or_none(base_node, name) if base_node else None
        v_payload = _prop_payload(vp)
        b_payload = _prop_payload(bp)

        if vp is None:
            # Vendor doesn't publish this property → nothing to mirror.
            # We only log misses for props where the base default really
            # matters; otherwise the log noise would drown the signal.
            # When the base DOES carry a value, say so explicitly: an
            # overlay cannot delete a base property, so the base default
            # stays in effect and the log is the only trace of that.
            if bp is None and kind == 'gpio':
                args['logger'].info(f"gap[NO-VENDOR] {slot_label}/{name}: absent both sides")
            elif bp is not None and kind == 'gpio':
                args['logger'].info(
                    f"gap[NO-VENDOR] {slot_label}/{name}: vendor lacks it, base default kept "
                    "(an overlay cannot delete a base property)")
            continue

        if v_payload == b_payload:
            args['logger'].info(f"gap[SAME] {slot_label}/{name}: base already matches vendor")
            continue

        if kind == 'gpio':
            # Raw phandles differ between trees even for the same wire.
            v_desc = _describe_gpio(_gpio_prop_signature(user_dt, user_symbols, user_node, name))
            b_desc = (_describe_gpio(_gpio_prop_signature(base_dt, base_symbols, base_node, name))
                      if base_node is not None else None)
            if v_desc is not None and v_desc == b_desc:
                args['logger'].info(f"gap[SAME] {slot_label}/{name}: same wire on both sides ({v_desc})")
                continue
        else:
            v_desc, b_desc = _describe_words(vp), _describe_words(bp)

        if _overlay_already_has(overlay, ovl_target_path, name):
            args['logger'].info(f"gap[ALREADY-SET] {slot_label}/{name}: covered by earlier pass")
            continue

        if not _use_vendor(args, f"{slot_label}/{name}",
                           _DIVERGENCE_WHAT.get(name, f"{slot_label} {name}"),
                           b_desc, v_desc):
            continue

        if kind == 'gpio':
            if _vendor_gpio_to_overlay(user_dt, user_symbols, base_symbols,
                                       overlay, user_node, name,
                                       ovl_target_path, slot_label, args):
                args['logger'].info(f"gap[CLOSED] {slot_label}/{name}: mirrored vendor → overlay")
        elif kind == 'words':
            overlay.set_property(name, list(vp.data), path=ovl_target_path)
            args['logger'].info(f"gap[CLOSED] {slot_label}/{name}={list(vp.data)}")
        elif kind == 'string':
            overlay.set_property(name, list(vp.data), path=ovl_target_path)
            args['logger'].info(f"gap[CLOSED] {slot_label}/{name}={list(vp.data)}")
        elif kind == 'bool':
            overlay.set_property(name, True, path=ovl_target_path)
            args['logger'].info(f"gap[CLOSED] {slot_label}/{name}=<bool>")


SD2_SAFE_HZ = 100000000  # the clone boards' stock clock for the second slot


def mirror_sd2_clock(base_dt, user_dt, overlay, args):
    """Second card slot (&sdio, ff380000): never faster than the stock DTB.

    The original base runs it at 150 MHz like the R36S, but clone boards
    whose vendor set 100 MHz retune, time out and stall at 150 (#105). Only
    a lower stock clock goes in: a higher one would push a slot past the
    speed our base was validated at."""
    user_node = None
    for path in ('/dwmmc@ff380000', '/mmc@ff380000'):
        user_node = _node_or_none(user_dt, path)
        if user_node is not None:
            break
    if user_node is None:
        args['logger'].info("gap[NO-VENDOR] sd2-clock: vendor has no second card slot")
        return
    if any(_prop_or_none(user_node, p) is not None for p in ('non-removable', 'supports-sdio')):
        args['logger'].info("gap[NO-VENDOR] sd2-clock: the vendor wires that slot to an SDIO module")
        return
    vp = _prop_or_none(user_node, 'max-frequency')
    base_sdio = _prop_or_none(_node_or_none(base_dt, '/__symbols__'), 'sdio')
    base_node = _node_or_none(base_dt, base_sdio.value) if base_sdio else None
    bp = _prop_or_none(base_node, 'max-frequency') if base_node else None
    if vp is None or bp is None:
        args['logger'].info("gap[NO-VENDOR] sd2-clock: no clock on one side, base default kept")
        return
    vendor_hz, base_hz = vp.data[0], bp.data[0]
    if 'SD2S' in args.get('flags', []):
        # #105: an R36S V12 whose stock DTB says 150 MHz but whose slot
        # retunes, times out and falls to 50 MHz at 150; stable at 100.
        # The owner opts in; the cap never raises a slower stock clock.
        hz = min(SD2_SAFE_HZ, vendor_hz, base_hz)
        sd = add_overlay(overlay, '&sdio')
        overlay.set_property('max-frequency', hz, path=sd.path + '/__overlay__')
        args['logger'].info(f"gap[CLOSED] sd2-clock: SD2S, second slot capped at {hz} Hz")
        return
    if vendor_hz >= base_hz:
        args['logger'].info(f"gap[SAME] sd2-clock: stock {vendor_hz} Hz, base {base_hz} Hz kept")
        return
    if not _use_vendor(args, 'sd2-clock', 'Second card slot top speed',
                       f"{base_hz // 1000000} MHz", f"{vendor_hz // 1000000} MHz"):
        return
    sd = add_overlay(overlay, '&sdio')
    overlay.set_property('max-frequency', vendor_hz, path=sd.path + '/__overlay__')
    args['logger'].info(f"gap[CLOSED] sd2-clock: second slot capped at {vendor_hz} Hz like the stock DTB")


def mirror_anti_gap(base_dt, user_dt, overlay, ctx, args):
    """Run the mirror pass for every known slot. ctx carries pre-allocated
    overlay fragments so we write into them instead of opening duplicates."""
    if base_dt is None:
        args['logger'].info("anti-gap: no base DTB available, mirror pass skipped")
        return

    # Slot keys are all `.get()`-style because the SDORIG+odroidgo3
    # short-circuit returns from make_dtbo before allocating the joypad
    # and codec fragments. In that path only the panel and the hp-det
    # slots run.
    base_symbols = _node_or_none(base_dt, '/__symbols__')

    # --- panel slot ---
    user_panel_path = ctx.get('user_panel_path')
    panel_ovl_path  = ctx.get('panel_ovl_path')
    if user_panel_path and panel_ovl_path:
        base_panel_path = '/dsi@ff450000/panel@0'
        if not _node_or_none(base_dt, base_panel_path):
            # Some base DTBs (eeclone) use a different DSI address;
            # follow the base's `dsi` symbol as a fallback.
            base_dsi = _prop_or_none(base_symbols, 'dsi')
            if base_dsi:
                base_panel_path = base_dsi.value + '/panel@0'
        mirror_slot(base_dt, user_dt, overlay, 'panel',
                    base_panel_path, user_panel_path,
                    panel_ovl_path, _PANEL_GAP_PROPS, args)

    # --- joypad slot ---
    jp_ovl_root = ctx.get('jp_ovl_path')
    if jp_ovl_root:
        # The eeclone base names its node /joypad; follow the label.
        base_jp_path = '/odroidgo3-joypad'
        if not _node_or_none(base_dt, base_jp_path):
            base_jp = _prop_or_none(base_symbols, 'joypad')
            if base_jp:
                base_jp_path = base_jp.value
        mirror_slot(base_dt, user_dt, overlay, 'joypad',
                    base_jp_path, '/odroidgo3-joypad',
                    jp_ovl_root, _JOYPAD_GAP_PROPS, args)

    # --- audio slot ---
    # The hp-det gpio uses the multi-source helper so legacy vendor
    # spellings (/rk_headset headset_gpio, bare hp-det-gpio) close the
    # gap too. NAm boards keep the base rk817-sound card and thus never
    # allocate audio_ovl_path; audio_fallback_ovl_path (inside the panel
    # fragment, which targets /) gives the mirror a place to write.
    audio_target = ctx.get('audio_ovl_path') or ctx.get('audio_fallback_ovl_path')
    if audio_target:
        mirror_hpdet(base_dt, user_dt, overlay, audio_target, args)

    # --- codec slot ---
    # The rk817 codec subnode carries the speaker amp gate
    # (spk-ctl-gpios); it moved between board revisions of the same
    # family, so mirror it per board. When the vendor dropped the prop
    # the base default stays (an overlay cannot delete it); mirror_slot
    # logs that case.
    codec_target = ctx.get('codec_ovl_path')
    if codec_target:
        codec_props = _CODEC_GAP_PROPS
        if ctx.get('amp_owns_spk_ctl'):
            codec_props = [p for p in codec_props if p[0] != 'spk-ctl-gpios']
            args['logger'].info("gap[OWNED] codec/spk-ctl-gpios: the amplifier node drives that line")
        mirror_slot(base_dt, user_dt, overlay, 'codec',
                    '/i2c@ff180000/pmic@20/codec', '/i2c@ff180000/pmic@20/codec',
                    codec_target, codec_props, args)

    # --- clone battery-LED slot ---
    mirror_clone_leds(base_dt, user_dt, overlay, ctx, args)

    # --- PMIC interrupt slot ---
    mirror_pmic_int(base_dt, user_dt, overlay, ctx, args)

    # --- built-in Wi-Fi supply slot ---
    mirror_wifi_ldo(base_dt, user_dt, overlay, ctx, args)

    # --- CPU top speed slot ---
    mirror_cpu_opp(base_dt, user_dt, overlay, ctx, args)

    # --- second card slot clock ---
    mirror_sd2_clock(base_dt, user_dt, overlay, args)


# ============================================================================
# End Tier 4
# ============================================================================


# ============================================================================
# Tier 5: VBUS / USB host-power translation
# ----------------------------------------------------------------------------
# Our base DTB is an "open switch": the OTG controller (&usb20_otg) is okay
# with dr_mode=otg, but it ships NO vbus wiring, so a USB device in host mode
# (a Wi-Fi dongle) never receives 5V. How a board powers that vbus lives only
# in the user's stock DTB, and differs per board:
#
#   Shape A (R36S / clones): a regulator-fixed (e.g. vcc_host), GPIO-enabled,
#     possibly behind a supply chain, referenced by the OTG node's
#     vbus-supply.
#   Shape B (Soysauce):      the rk817 PMIC's OTG_SWITCH boost, switched by
#     the charger driver off the usb2-phy extcon (ID/vbus role detection).
#
# Per the "translate the whole DTB into the DTBO" rule, we copy the ENTIRE
# vbus subtree (every property of every regulator in the chain) into the
# overlay instead of cherry-picking props. We only ANCHOR to base labels for
# nodes the base genuinely owns (gpio0-3, usb20_otg, rk817, rk817_charger,
# u2phy). Cross-kernel paths drift (usb2-phy@100 vs usb2phy@100) and some
# labels are renamed (dcdc_boost vs usb_midu), so phandles are rebound by
# symbol NAME, never by path; anything that can't anchor is logged NO-FIXUP
# rather than dropped silently.
# ============================================================================

USER_OTG_PATH = '/usb@ff300000'
_VBUS_SUPPLY_DEPTH = 4
# Properties whose first cell is a phandle (remaining cells are specifiers).
_PHANDLE_HEAD_PROPS = frozenset({'gpio', 'extcon'})


def _is_supply(name):
    return name.endswith('-supply')


def _base_exports(base_symbols, sym_name):
    return base_symbols is not None and any(
        p.name == sym_name for p in base_symbols.props)


def _vendor_symbol_for_path(user_symbols, path):
    if user_symbols is None:
        return None
    return next((p.name for p in user_symbols.props if p.value == path), None)


def _emit_phandle_prop(user_dt, user_symbols, base_symbols, overlay, prop,
                       ovl_path, internal_map, log_prefix, args):
    """Translate one phandle-bearing property (gpio / extcon / *-supply). Cell
    0 is the phandle, the rest are specifier cells copied verbatim. The
    phandle is rebound to an overlay-local node (internal_map, keyed by vendor
    path) or to a base label of the same NAME; otherwise it is logged
    NO-FIXUP so nothing fails silently. Returns True if bound."""
    if not isinstance(prop, fdt.PropWords):
        return False
    data = list(prop.data)
    if not data:
        return False
    try:
        path = resolve_phandle(user_dt, data[0])
    except Exception:
        args['logger'].info(
            f"gap[NO-FIXUP] {log_prefix}/{prop.name}: phandle unresolved")
        return False
    rest = data[1:]
    if path in internal_map:
        overlay.set_property(prop.name, [internal_map[path]] + rest, path=ovl_path)
        add_local_fixup(overlay, ovl_path, prop.name)
        args['logger'].info(
            f"gap[VBUS] {log_prefix}/{prop.name} -> overlay-local {path}")
        return True
    sym = _vendor_symbol_for_path(user_symbols, path)
    if sym and _base_exports(base_symbols, sym):
        overlay.set_property(prop.name, [0xffffffff] + rest, path=ovl_path)
        add_fixup(overlay, sym, ovl_path + ':' + prop.name + ':0')
        args['logger'].info(f"gap[VBUS] {log_prefix}/{prop.name} -> base &{sym}")
        return True
    args['logger'].info(
        f"gap[NO-FIXUP] {log_prefix}/{prop.name}: target {path} (sym={sym!r}) "
        f"is neither base-exported nor overlay-local")
    return False


def _translate_pin_group(user_dt, user_symbols, base_symbols, overlay,
                         group_node, args):
    """Materialize a rockchip pin-mux group (a node carrying `rockchip,pins`)
    into the overlay under &pinctrl. Each 4-cell entry is <bank pin func
    pcfg-phandle>; the pin-config phandle (4th cell, e.g. &pcfg_pull_none) is
    rebound to the base label of the same NAME. Returns the overlay-local
    phandle of the group, or None if any pin-config can't be anchored (in
    which case the caller falls back to the GPIO-default-mux assumption)."""
    pins = _prop_or_none(group_node, 'rockchip,pins')
    if not isinstance(pins, fdt.PropWords) or not pins.data:
        return None
    data = list(pins.data)
    if len(data) % 4 != 0:
        args['logger'].info(
            f"gap[VBUS] pinctrl {group_node.name}: rockchip,pins not a "
            f"multiple of 4 cells, skipped")
        return None
    out = []
    pcfg_fixups = []  # (byte_offset, base_symbol)
    for i in range(0, len(data), 4):
        bank, pin, func, pcfg = data[i:i + 4]
        try:
            pcfg_sym = _vendor_symbol_for_path(
                user_symbols, resolve_phandle(user_dt, pcfg))
        except Exception:
            pcfg_sym = None
        if not pcfg_sym or not _base_exports(base_symbols, pcfg_sym):
            args['logger'].info(
                f"gap[NO-FIXUP] pinctrl {group_node.name}: pin-config "
                f"{pcfg_sym!r} not base-exported, group skipped")
            return None
        out += [bank, pin, func, 0xffffffff]
        pcfg_fixups.append(((i + 3) * 4, pcfg_sym))
    # Unique name so we never merge with an identically-named base group.
    gname = group_node.name + '-vbus-ovl'
    frag = add_overlay(overlay, '&pinctrl')
    gpath = frag.path + '/__overlay__/' + gname
    overlay.set_property('rockchip,pins', out, path=gpath)
    ph = overlay.add_label('pin_' + gname.replace('-', '_'))
    overlay.set_property('phandle', ph, path=gpath)
    for off, sym in pcfg_fixups:
        add_fixup(overlay, sym, gpath + ':rockchip,pins:' + str(off))
    args['logger'].info(
        f"gap[VBUS] pinctrl group {group_node.name} translated "
        f"({len(out) // 4} pins)")
    return ph


def _translate_regulator_node(user_dt, user_symbols, base_symbols, overlay,
                              src_node, ovl_path, internal_map, log_prefix,
                              args):
    """Copy EVERY property of a vendor regulator node onto the overlay so no
    detail is left out. Phandle props are rebound; phandle/status/reg
    housekeeping is regenerated by the caller; pinmux groups are noted but
    not translated (GPIO pads default to the GPIO function on RK3326)."""
    for p in src_node.props:
        if p.name in ('phandle', 'linux,phandle', 'reg', 'status'):
            continue
        if p.name == 'pinctrl-names':
            _set_prop_on_overlay(overlay, p, ovl_path)  # plain string list
            continue
        if p.name.startswith('pinctrl-') and p.name[len('pinctrl-'):].isdigit():
            # A pinctrl-N is a phandle list of pin-mux groups. Translate each
            # group into the overlay and rebind this property to the local
            # phandles. If any group can't be anchored, drop the property and
            # fall back to the RK3326 GPIO-default mux (still works for a
            # plain enable GPIO).
            if not isinstance(p, fdt.PropWords) or not p.data:
                continue
            local_phs, ok = [], True
            for cell in p.data:
                try:
                    grp = user_dt.get_node(resolve_phandle(user_dt, cell))
                except Exception:
                    ok = False
                    break
                gph = _translate_pin_group(user_dt, user_symbols, base_symbols,
                                           overlay, grp, args)
                if gph is None:
                    ok = False
                    break
                local_phs.append(gph)
            if ok and local_phs:
                overlay.set_property(p.name, local_phs, path=ovl_path)
                if len(local_phs) == 1:
                    add_local_fixup(overlay, ovl_path, p.name)
                else:
                    overlay.set_property(
                        p.name, [i * 4 for i in range(len(local_phs))],
                        path='__local_fixups__' + ovl_path)
                args['logger'].info(
                    f"gap[VBUS] {log_prefix}/{p.name} -> {len(local_phs)} "
                    f"overlay pin group(s)")
            else:
                args['logger'].info(
                    f"gap[VBUS] {log_prefix}/{p.name} not translated (pin group "
                    f"unresolved); RK3326 GPIO-default mux assumed")
            continue
        if p.name in _PHANDLE_HEAD_PROPS or _is_supply(p.name):
            _emit_phandle_prop(user_dt, user_symbols, base_symbols, overlay,
                               p, ovl_path, internal_map, log_prefix, args)
        else:
            _set_prop_on_overlay(overlay, p, ovl_path)


def _materialize_regulator(user_dt, user_symbols, base_symbols, overlay,
                           reg_node, internal_map, depth, args):
    """Copy a vendor regulator (and, recursively, its supply chain) into the
    overlay as a top-level node, registering it in internal_map keyed by the
    vendor node path so referrers can bind to it. Returns the vendor path on
    success, or None when the node is base-owned or the chain is truncated."""
    path = dt_path(reg_node)
    if path in internal_map:
        return path
    sym = _vendor_symbol_for_path(user_symbols, path)
    if sym and _base_exports(base_symbols, sym):
        # Base already owns this node; referrers fix up to it by name.
        return None
    if depth <= 0:
        args['logger'].info(f"gap[VBUS] supply chain truncated at {path} (depth)")
        return None

    # Materialize this regulator's own supplies first so our props can bind
    # to them as overlay-local references.
    for p in reg_node.props:
        if _is_supply(p.name) and isinstance(p, fdt.PropWords) and p.data:
            try:
                src = user_dt.get_node(resolve_phandle(user_dt, p.data[0]))
            except Exception:
                continue
            _materialize_regulator(user_dt, user_symbols, base_symbols,
                                   overlay, src, internal_map, depth - 1, args)

    frag = add_overlay(overlay, '/')
    node_path = frag.path + '/__overlay__/' + reg_node.name
    _translate_regulator_node(user_dt, user_symbols, base_symbols, overlay,
                              reg_node, node_path, internal_map,
                              f'supply:{reg_node.name}', args)
    ph = overlay.add_label(reg_node.name)
    overlay.set_property('phandle', ph, path=node_path)
    internal_map[path] = ph
    args['logger'].info(
        f"gap[VBUS] materialized regulator {reg_node.name} ({path})")
    return path


def _find_named_regulator(user_dt, reg_name):
    """Return the vendor regulator node whose regulator-name == reg_name."""
    try:
        for p in user_dt.search('regulator-name', fdt.ItemType.PROP_STRINGS):
            # PropStrings.data is the list of strings; .value would be the
            # scalar string, so .value[0] is its first character (a trap).
            if p.data and p.data[0] == reg_name:
                return p.parent
    except Exception:
        pass
    return None


def _find_charger_with_extcon(user_dt):
    """Return the vendor charger node that carries an `extcon`, or None."""
    try:
        for p in user_dt.search('extcon', fdt.ItemType.PROP_WORDS):
            node = p.parent
            comp = _prop_or_none(node, 'compatible')
            if comp and any('charger' in s for s in comp.data):
                return node
    except Exception:
        pass
    return None




# ---------- Tier 6: internal WiFi hardware variants ------------------------
#
# Two clone families carry an INTERNAL WiFi module the generic clone base
# cannot describe, selected on the site as hardware variants:
#
#   RK915  (AISLPC R36T / R36T Max, R36S Ultra X): rk912/rk915 SDIO module
#          on the &sdio controller, which the clone base wires as the
#          second SD slot. Also turned on, as a divergence, for any stock
#          DTB that declares the module (resolve_rk915), with its pins.
#          Runtime overlays cannot delete properties, but mmc_of_parse
#          performs NO card-detection setup when "non-removable" is
#          present, so the base's cd-gpios goes inert and the controller
#          can be repurposed. The rk915 driver and the supports-rk912
#          kernel cap ship in the OS image and are no-ops without these
#          DT properties.
#
#   USBMUX (XiFan R36Max2): USB WiFi module sharing the OTG data lines
#          with the physical port through a mux GPIO. Kernel patch 0026
#          reads switch-gpios on the otg-port PHY node and exposes
#          usb_switch_gpio/usb_switch_ext in sysfs; wifictl follows the
#          WiFi toggle (WiFi off = external port active), which is the
#          behaviour users know from the stock OS.

# R36T Max wiring, the values the RK915 fragment used before it read the
# stock DTB: power enable on GPIO0_A2, host wake on GPIO0_A5, both
# active high. They stay the fallback for a stock DTB that names neither.
_RK915_POWER = ('gpio0', 2, 0)
_RK915_WAKE = ('gpio0', 5, 0)
_RK915_CHIPS = ('rk915', 'rk912')


def _walk_nodes(node):
    yield node
    for sub in node.nodes:
        yield from _walk_nodes(sub)


def _vendor_rk915(dt):
    """What the stock DTB says about an rk912/rk915 SDIO Wi-Fi module:
    None when it declares none, else a dict with the power and host-wake
    signatures it names (each None when absent or unresolvable). A module
    is declared by a wlan-platdata node whose wifi_chip_type is rk915 or
    rk912 (the Rockchip BSP rfkill-wlan description), or by the BSP
    supports-rk912 cap on an enabled SDIO controller."""
    symbols = _node_or_none(dt, '/__symbols__')
    wlan = None
    chip = None
    for node in _walk_nodes(dt.root):
        comp = _prop_or_none(node, 'compatible')
        if comp is None or 'wlan-platdata' not in list(getattr(comp, 'data', []) or []):
            continue
        st = _prop_or_none(node, 'status')
        if st is not None and str(st.value) not in ('okay', 'ok'):
            continue
        ct = _prop_or_none(node, 'wifi_chip_type')
        wlan = node
        chip = str(ct.value).strip().lower() if ct is not None else None
        break

    cap = False
    sdio_path = _prop_or_none(symbols, 'sdio') if symbols is not None else None
    sdio = _node_or_none(dt, str(sdio_path.value)) if sdio_path is not None else None
    if sdio is not None and _prop_or_none(sdio, 'supports-rk912') is not None:
        st = _prop_or_none(sdio, 'status')
        cap = st is None or str(st.value) in ('okay', 'ok')

    if chip not in _RK915_CHIPS and not cap:
        return None
    power = wake = None
    if wlan is not None and symbols is not None:
        power = _gpio_prop_signature(dt, symbols, wlan, 'WIFI,poweren_gpio')
        wake = _gpio_prop_signature(dt, symbols, wlan, 'WIFI,host_wake_irq')
    # Only plain gpioN banks translate into the overlay's fixups.
    ok = lambda sig: sig if sig and str(sig[0]).startswith('gpio') \
        and str(sig[0])[4:].isdigit() else None
    return {'chip': chip or 'rk912 cap', 'power': ok(power), 'wake': ok(wake)}


def _rk915_pin(args, key, what, default, stock):
    """The stock pin unless it is absent or the user kept the R36T Max one."""
    if stock is None or stock == default:
        return default
    if _use_vendor(args, key, what, _describe_gpio(default) + ' (R36T Max)',
                   _describe_gpio(stock)):
        return stock
    return default


def resolve_rk915(base_dt, user_dt, args):
    """Pins for the RK915 fragment, or None when it is not wanted. The
    R36T Max option (RK915 flag) always wants it. Otherwise it follows the
    stock DTB: a board that declares the module (R36S Ultra X, a clone on
    rk3326-evb-lp3-v12) gets it as a divergence, since the base describes
    &sdio as a second SD slot whose card detect sits on the very pin that
    powers the module (GPIO0_A2), so with the base value the chip never
    powers up. Pins come from WIFI,poweren_gpio / WIFI,host_wake_irq;
    the driver's only interrupt is host-wake, so a wrong pin leaves it
    deaf even when powered."""
    stock = _vendor_rk915(user_dt)
    forced = 'RK915' in args['flags']
    if stock is None and not forced:
        return None
    if not forced:
        bsyms = _node_or_none(base_dt, '/__symbols__') if base_dt is not None else None
        if bsyms is not None and _prop_or_none(bsyms, 'sdio') is None:
            args['logger'].info("wifi: stock DTB declares an RK915 module, "
                                "but the base has no &sdio; skipped")
            return None
        args['logger'].info(f"wifi: stock DTB declares an SDIO Wi-Fi module ({stock['chip']})")
        if not _use_vendor(args, 'wifi/rk915', 'Internal Wi-Fi on the SDIO bus (RK915)',
                           'second SD card slot', 'RK915 Wi-Fi module'):
            return None
    stock = stock or {'power': None, 'wake': None}
    power = _rk915_pin(args, 'wifi/rk915-power', 'Wi-Fi module power pin',
                       _RK915_POWER, stock['power'])
    wake = _rk915_pin(args, 'wifi/rk915-host-wake', 'Wi-Fi module wake pin',
                      _RK915_WAKE, stock['wake'])
    return {'power': power, 'wake': wake}


def add_rk915_sdio_wifi(overlay, args, power=_RK915_POWER, wake=_RK915_WAKE):
    """power/wake are (gpioN, pin, flags) as the stock DTB names them."""
    root = add_overlay(overlay, '/')
    rp = root.path + '/__overlay__'
    p_sym, p_pin, p_flags = power
    w_sym, w_pin, w_flags = wake
    w_low = bool(w_flags & 1)

    # pinctrl entries merge into the base /pinctrl node
    en_pins = rp + '/pinctrl/sdio-pwrseq/wifi-enable-h'
    overlay.set_property('rockchip,pins', [int(p_sym[4:]), p_pin, 0, 0xffffffff], path=en_pins)
    en_ph = overlay.add_label('overlay_wifi_enable_h')
    overlay.set_property('phandle', en_ph, path=en_pins)
    add_fixup(overlay, 'pcfg_pull_none', en_pins + ':rockchip,pins:12')

    wake_pins = rp + '/pinctrl/sdio-pwrseq/wifi-host-wake-l'
    overlay.set_property('rockchip,pins', [int(w_sym[4:]), w_pin, 0, 0xffffffff], path=wake_pins)
    wake_ph = overlay.add_label('overlay_wifi_host_wake_l')
    overlay.set_property('phandle', wake_ph, path=wake_pins)
    add_fixup(overlay, 'pcfg_pull_up' if w_low else 'pcfg_pull_down',
              wake_pins + ':rockchip,pins:12')

    # mmc-pwrseq-simple holds the module in reset (= unpowered) until the
    # host is up, then releases it. Its reset line is asserted at the
    # opposite level of the power enable, hence the flipped polarity. On
    # the clone base the default pin (GPIO0_A2) is the slot-2 card detect,
    # inert once non-removable is set on &sdio below: mmc_of_parse sets up
    # no card detection for a non-removable slot, and an overlay cannot
    # delete the base cd-gpios.
    pwr = rp + '/sdio-pwrseq'
    overlay.set_property('compatible', 'mmc-pwrseq-simple', path=pwr)
    overlay.set_property('pinctrl-names', 'default', path=pwr)
    overlay.set_property('pinctrl-0', en_ph, path=pwr)
    add_local_fixup(overlay, pwr, 'pinctrl-0')
    overlay.set_property('post-power-on-delay-ms', 2000, path=pwr)
    overlay.set_property('reset-gpios', [0xffffffff, p_pin, (p_flags & 1) ^ 1], path=pwr)
    add_fixup(overlay, p_sym, pwr + ':reset-gpios:0')
    pwr_ph = overlay.add_label('overlay_sdio_pwrseq')
    overlay.set_property('phandle', pwr_ph, path=pwr)

    sd = add_overlay(overlay, '&sdio')
    sp = sd.path + '/__overlay__'
    overlay.set_property('#address-cells', 1, path=sp)
    overlay.set_property('#size-cells', 0, path=sp)
    overlay.set_property('bus-width', 4, path=sp)
    overlay.set_property('disable-wp', None, path=sp)
    overlay.set_property('max-frequency', 50000000, path=sp)
    overlay.set_property('keep-power-in-suspend', None, path=sp)
    overlay.set_property('mmc-pwrseq', pwr_ph, path=sp)
    add_local_fixup(overlay, sp, 'mmc-pwrseq')
    overlay.set_property('no-mmc', None, path=sp)
    overlay.set_property('no-sd', None, path=sp)
    overlay.set_property('cap-sdio-irq', None, path=sp)
    overlay.set_property('non-removable', None, path=sp)
    overlay.set_property('supports-sdio', None, path=sp)
    overlay.set_property('supports-rk912', None, path=sp)
    overlay.set_property('status', 'okay', path=sp)

    wifi = sp + '/wifi@1'
    overlay.set_property('reg', 1, path=wifi)
    overlay.set_property('interrupt-names', 'host-wake', path=wifi)
    overlay.set_property('interrupt-parent', 0xffffffff, path=wifi)
    add_fixup(overlay, w_sym, wifi + ':interrupt-parent:0')
    overlay.set_property('interrupts', [w_pin, 8 if w_low else 4], path=wifi)
    overlay.set_property('pinctrl-names', 'default', path=wifi)
    overlay.set_property('pinctrl-0', wake_ph, path=wifi)
    add_local_fixup(overlay, wifi, 'pinctrl-0')

    args['logger'].info(
        "wifi: RK915 fragment emitted (internal rk912/rk915 SDIO module on &sdio; "
        f"power {_describe_gpio(power)}, host wake {_describe_gpio(wake)})")


def add_usb_wifi_mux(overlay, args):
    root = add_overlay(overlay, '/')
    rp = root.path + '/__overlay__'

    # 3v3 rail of the internal USB WiFi module (always-on, enable-active-low)
    pins = rp + '/pinctrl/vcc5-usb1/vcc5-usb1'
    overlay.set_property('rockchip,pins', [0, 1, 0, 0xffffffff], path=pins)
    pins_ph = overlay.add_label('overlay_vcc5_usb1')
    overlay.set_property('phandle', pins_ph, path=pins)
    add_fixup(overlay, 'pcfg_pull_none', pins + ':rockchip,pins:12')

    reg = rp + '/vbus-wifi'
    overlay.set_property('compatible', 'regulator-fixed', path=reg)
    overlay.set_property('regulator-name', 'vbus_wifi', path=reg)
    overlay.set_property('regulator-min-microvolt', 3300000, path=reg)
    overlay.set_property('regulator-max-microvolt', 3300000, path=reg)
    overlay.set_property('gpio', [0xffffffff, 1, 0], path=reg)
    add_fixup(overlay, 'gpio0', reg + ':gpio:0')
    overlay.set_property('pinctrl-names', 'default', path=reg)
    overlay.set_property('pinctrl-0', pins_ph, path=reg)
    add_local_fixup(overlay, reg, 'pinctrl-0')
    overlay.set_property('enable-active-low', None, path=reg)
    overlay.set_property('regulator-always-on', None, path=reg)
    overlay.set_property('regulator-boot-on', None, path=reg)

    # enable the otg-port PHY with the mux gpio (patch 0026 semantics:
    # low = internal WiFi at boot, sysfs usb_switch_gpio flips it)
    phy = add_overlay(overlay, '&u2phy_otg')
    pp = phy.path + '/__overlay__'
    overlay.set_property('status', 'okay', path=pp)
    overlay.set_property('switch-gpios', [0xffffffff, 7, 1], path=pp)
    add_fixup(overlay, 'gpio0', pp + ':switch-gpios:0')

    args['logger'].info(
        "wifi: USBMUX fragment emitted (internal USB module muxed with the OTG port)")


def _mirror_vbus_stock(base_dt, user_dt, overlay, args):
    """Tier 5: translate the stock DTB's USB host-power (vbus) wiring into the
    overlay so a dongle works in host mode. See the section header for the
    two board shapes we handle. Returns 'NO-VBUS' when the stock DTB says
    nothing about it, 'A' or 'B' for the shape it found."""
    if base_dt is None:
        args['logger'].info("vbus: no base DTB available, pass skipped")
        return
    user_symbols = _node_or_none(user_dt, '/__symbols__')
    base_symbols = _node_or_none(base_dt, '/__symbols__')
    if user_symbols is None:
        args['logger'].info("vbus: vendor has no __symbols__, skipping")
        return
    otg = _node_or_none(user_dt, USER_OTG_PATH)
    if otg is None:
        args['logger'].info(f"gap[NO-VBUS] vbus: vendor lacks {USER_OTG_PATH}")
        return 'NO-VBUS'

    internal_map = {}

    # ---- Shape A: OTG node has an explicit vbus-supply -> a regulator -------
    vbus_sup = _prop_or_none(otg, 'vbus-supply')
    if isinstance(vbus_sup, fdt.PropWords) and vbus_sup.data:
        try:
            reg = user_dt.get_node(resolve_phandle(user_dt, vbus_sup.data[0]))
        except Exception:
            reg = None
        if reg is not None:
            mat = _materialize_regulator(user_dt, user_symbols, base_symbols,
                                         overlay, reg, internal_map,
                                         _VBUS_SUPPLY_DEPTH, args)
            fb = add_overlay(overlay, '&usb20_otg')
            otgp = fb.path + '/__overlay__'
            if mat and mat in internal_map:
                overlay.set_property('vbus-supply', internal_map[mat], path=otgp)
                add_local_fixup(overlay, otgp, 'vbus-supply')
                args['logger'].info(
                    "gap[VBUS-A] CLOSED: vbus-supply -> overlay-local regulator")
                return 'A'
            reg_path = dt_path(reg)
            sym = _vendor_symbol_for_path(user_symbols, reg_path)
            if sym and _base_exports(base_symbols, sym):
                overlay.set_property('vbus-supply', 0xffffffff, path=otgp)
                add_fixup(overlay, sym, otgp + ':vbus-supply:0')
                args['logger'].info(
                    f"gap[VBUS-A] CLOSED: vbus-supply -> base &{sym}")
                return 'A'
            args['logger'].info(
                "gap[VBUS-A] PARTIAL: regulator translated but anchor unresolved")
            return 'A'

    # ---- Shape B: rk817 OTG_SWITCH boost -> DELIBERATELY NOT INJECTED -------
    # Empirically (Soysauce, 2026-06-26) the dongle comes up in host mode with
    # NO vbus injection at all. The base DTB keeps the rk817 BOOST (usb_midu)
    # regulator-always-on, and dwc2 in host mode (USB_MODE=disabled) already
    # powers the OTG port from it, so a dongle gets its 5V without any overlay.
    #
    # Grafting OTG_SWITCH + vbus-supply (even on-demand, regulator-boot-on and
    # NOT always-on) only LOADS that always-on boost with the dongle's light
    # idle draw. A loaded rk817 boost at light load runs in PFM and coil-whines
    # audibly, and wastes the extra as heat. The 6.12 driver exposes no mode
    # control for it (rk817_boost_ops has no .set_mode), so the whine cannot be
    # tuned to PWM and quieted.
    #
    # A side-by-side test of two generated overlays settled it: WITH the
    # OTG_SWITCH injection the dongle worked but the boost whined and ran warm;
    # WITHOUT it (panel-only overlay) the dongle worked AND was silent. So for
    # the OTG-boost shape we inject nothing and rely on the base boost + host
    # mode. (Shape A above, a real load-switch like the Clone's vcc_host, does
    # not whine and is left intact.)
    otg_switch = _find_named_regulator(user_dt, 'otg_switch')
    if otg_switch is not None:
        args['logger'].info(
            "gap[VBUS-B] SKIPPED: OTG-boost board. The base keeps the rk817 "
            "BOOST always-on and dwc2 host mode already powers vbus; injecting "
            "OTG_SWITCH would only load the boost and cause an audible coil "
            "whine for no functional gain.")
        return 'B'

    args['logger'].info(
        "gap[NO-VBUS] vbus: stock describes neither vbus-supply nor OTG_SWITCH")
    return 'NO-VBUS'


# OTG flag: "Turn on the USB port's power (PB7)". On some R36S boards (V21
# 2642 and the 2550/2552, V22 and Y02 stock DTBs) the OTG port's 5V goes
# through a load switch on gpio0 PB7 that their stock DTB never describes:
# the rk817 boost is on (Shape B, or nothing at all), but the switch stays
# open and a Wi-Fi dongle never comes up. The R36S base holds that pin low
# with a gpio-hog (rumble_en_hold_low, issue #25: on other boards PB7
# drives the rumble motor, which ran non-stop). The flag adds what Shape A
# emits for a stock DTB that does describe it (the R36S original): a fixed
# regulator on gpio0 PB7, always on, as the OTG port's vbus-supply. A
# fixed regulator requests its GPIO non-exclusively, so it drives the
# hogged line high, as it does on those boards. Never on top of Shape A,
# and only on the R36S base: the pin is the user's choice, and the hint
# says to turn it off again if the console vibrates.
_OTG_HOG_PATH = '/pinctrl/gpio@ff040000/rumble-en-hold-low'
_OTG_PB7 = 15


def force_otg_power(base_dt, overlay, args):
    base_symbols = _node_or_none(base_dt, '/__symbols__') if base_dt else None
    if (_node_or_none(base_dt, _OTG_HOG_PATH) is None
            or not all(_base_exports(base_symbols, s)
                       for s in ('gpio0', 'usb20_otg', 'vccsys'))):
        args['logger'].info("OTG: not the R36S base (no gpio0 PB7 hog), option left out")
        return
    frag = add_overlay(overlay, '/')
    reg = frag.path + '/__overlay__/vcc_host'
    overlay.set_property('compatible', 'regulator-fixed', path=reg)
    overlay.set_property('regulator-name', 'vcc-host', path=reg)
    overlay.set_property('gpio', [0xffffffff, _OTG_PB7, 0], path=reg)
    add_fixup(overlay, 'gpio0', reg + ':gpio:0')
    overlay.set_property('enable-active-high', None, path=reg)
    overlay.set_property('regulator-always-on', None, path=reg)
    overlay.set_property('vin-supply', 0xffffffff, path=reg)
    add_fixup(overlay, 'vccsys', reg + ':vin-supply:0')
    ph = overlay.add_label('vcc_host')
    overlay.set_property('phandle', ph, path=reg)
    otgp = add_overlay(overlay, '&usb20_otg').path + '/__overlay__'
    overlay.set_property('vbus-supply', ph, path=otgp)
    add_local_fixup(overlay, otgp, 'vbus-supply')
    args['logger'].info("OTG: USB port power on gpio0 PB7 (vcc-host, always on) as vbus-supply")


def mirror_vbus(base_dt, user_dt, overlay, args):
    gap = _mirror_vbus_stock(base_dt, user_dt, overlay, args)
    if 'OTG' not in args['flags']:
        return
    if gap == 'A':
        args['logger'].info("OTG: the stock DTB already switches the USB power, option left out")
        return
    force_otg_power(base_dt, overlay, args)


def validate_vendor_dtb(dt, profile='r36s'):
    """Verify the user's DTB looks like a genuine BSP vendor extract
    before we try to mirror it. Returns None on success, or a string
    describing the first failed check (the caller raises so the user
    sees a single actionable message).

    `profile` is 'r36s' (the R36S family: every check) or 'rg351v'
    (panel only: no joypad, and no reset-gpios or gpioN labels, because
    that overlay routes no GPIO and the base already wires the panel).

    The checks are intentionally minimal: every signal here flags a DTB
    that is structurally incapable of producing a working overlay, not
    just a stylistic difference. False positives would block legitimate
    boards, so we err on the side of accepting unusual-but-functional
    extracts.
    """
    # 1. Symbol table must exist (compiled with `dtc -@`).
    if not dt.exist_node('/__symbols__'):
        return ("Your DTB lacks /__symbols__ (the phandle label table). "
                "Either upload the original DTB from your vendor's firmware "
                "package, or recompile your extracted DTS with `dtc -@`. "
                "Without it the generator cannot route any GPIO through "
                "the bootloader fixup mechanism.")
    symbols = dt.get_node('__symbols__')

    # 2. DSI label must be present (every Arch R panel overlay needs it
    # to locate the panel node, and our base DTBs all export it).
    dsi_prop = symbols.get_property('dsi')
    if dsi_prop is None:
        return ("Your DTB does not export the `dsi` label in /__symbols__. "
                "This is required to locate the MIPI panel node. The DTB "
                "looks partial or hand-trimmed; please upload the original "
                "vendor DTB instead.")
    dsipath = dsi_prop.value
    if not dt.exist_node(dsipath):
        return (f"Your DTB exports `dsi` as `{dsipath}` but the node does "
                f"not exist. The symbol table doesn't match the tree; "
                f"please upload the original vendor DTB.")

    # 3. Panel node must be present and carry the properties we read.
    panel_path = dsipath + '/panel@0'
    if not dt.exist_node(panel_path):
        return (f"Your DTB has no panel under `{panel_path}`. The generator "
                f"needs the vendor panel description to emit timings. "
                f"Please upload a vendor DTB that boots the original "
                f"firmware on this device.")
    panel = dt.get_node(panel_path)
    required_panel_props = ('dsi,lanes', 'dsi,flags', 'panel-init-sequence')
    if profile != 'rg351v':
        required_panel_props += ('reset-gpios',)
    missing = [p for p in required_panel_props
               if panel.get_property(p) is None]
    if missing:
        return (f"Your DTB's panel node is missing required properties "
                f"({', '.join(missing)}). This is the panel description "
                f"every vendor BSP DTB carries; the file you uploaded is "
                f"not a vendor BSP extract.")

    # 4. display-timings subnode with at least one mode.
    try:
        timings = panel.get_subnode('display-timings')
        if not list(timings.nodes):
            return ("Your DTB's panel has display-timings but no mode "
                    "subnode. Mode parameters (clock, hactive, vactive...) "
                    "are required.")
    except Exception:
        return ("Your DTB's panel node has no `display-timings` subnode. "
                "Required to derive panel timings.")

    if profile == 'rg351v':
        return None

    # 5. At least one GPIO controller must be exported. The fixups for
    # reset/enable/amp/hp-det rely on resolving these labels against the
    # ArchR base.
    gpio_syms = [p.name for p in symbols.props
                 if p.name.startswith('gpio') and len(p.name) == 5
                 and p.name[4].isdigit()]
    if not gpio_syms:
        return ("Your DTB's /__symbols__ exports no `gpioN` labels. "
                "Required to route the panel/audio/joypad GPIOs. The "
                "DTB looks stripped; upload the original vendor DTB.")

    # 6. At least one joypad-shape node must be present. We accept any
    # of /odroidgo3-joypad, /adc-keys, /play_joystick (different vendor
    # batches use different names).
    has_joypad_shape = any(dt.exist_node(p) for p in
                           ('/odroidgo3-joypad', '/adc-keys', '/play_joystick'))
    if not has_joypad_shape:
        msg = ("Your DTB has no joypad node (`/odroidgo3-joypad`, "
               "`/adc-keys` or `/play_joystick`). This is universal on "
               "R36S-family vendor DTBs, so this is not an R36S DTB or the "
               "file is incomplete.")
        compat = _root_compatible(dt)
        if any('odroidgo2' in c or 'rg351' in c for c in compat):
            msg += (f" Its compatible ({', '.join(compat)}) is the Odroid Go "
                    f"Advance / Anbernic RG351V family: if this is an RG351V, "
                    f"pick the \"Anbernic RG351V\" console (flag SDRG351V), "
                    f"which builds a panel-only overlay.")
        else:
            msg += (" If it comes from an Anbernic RG351V, pick the "
                    "\"Anbernic RG351V\" console (flag SDRG351V) instead.")
        return msg

    return None


def _root_compatible(dt):
    prop = dt.get_node('/').get_property('compatible')
    return list(prop.data) if prop is not None else []


# Panel node of the RG351V base (rk3326-anbernic-rg351v.dts, through
# rk3326-odroid-go.dtsi: `internal_display: panel@0` under dsi@ff450000).
RG351V_PANEL_PATH = '/dsi@ff450000/panel@0'


def make_rg351v_dtbo(dt, args, board='RG351V'):
    """Panel-only overlay for the Anbernic RG351V. The base DTB already
    wires reset-gpios, backlight and the vcc_lcd supplies of panel@0, and
    has its own input and audio, so the overlay only swaps the panel to
    the generic driver and hands it the vendor's description. No joypad,
    adc-keys, pinctrl or GPIO fixups: the R36S labels they rely on do not
    exist in this base.

    The BatleXP G350 (board='G350') goes the same way: it is a clone-type
    board that boots the clone image with its own DTB
    (rk3326-batlexp-g350.dtb, extlinux.conf.g350), which has its joypad,
    volume keys and audio; only the screen differs between batches, so the
    overlay carries the panel of the vendor DTB."""
    symbols = dt.get_node('__symbols__')
    panelpath = symbols.get_property('dsi').value + '/panel@0'
    if panelpath != RG351V_PANEL_PATH:
        raise RuntimeError(
            f"Your DTB puts the panel at `{panelpath}`, but the {board} base "
            f"has it at `{RG351V_PANEL_PATH}`. This does not look like an "
            f"RK3326 {board} DTB.")
    pdesc = [l for l in panel_to_desc(dt.get_node(panelpath), args) if l != '']

    overlay = fdt.FDT()
    overlay.header.version = 17
    panel_ovl = add_overlay(overlay, RG351V_PANEL_PATH)
    overlay.set_property('compatible', 'archr,generic-dsi', path=panel_ovl.path + '/__overlay__')
    overlay.set_property('panel_description', pdesc, path=panel_ovl.path + '/__overlay__')
    for deg in ('90', '180', '270'):
        if 'DR' + deg in args['flags']:
            overlay.set_property('rotation', int(deg), path=panel_ovl.path + '/__overlay__')
    args['logger'].info(board + ": panel-only overlay on " + RG351V_PANEL_PATH)
    return overlay.to_dtb()


def alias_batlexp_joypad(dt, args):
    """BatleXP G350 stock DTBs name the joypad /batlexp-joypad (driver
    batlexp-joypad). The node has the odroidgo3-joypad layout: amux-a/b/en
    gpios, button-adc-* and sw1..sw22 children with the same linux,code
    values. Rename it so the R36S path reads it like any other vendor
    joypad. (Only for the R36S profiles; the G350 itself takes SDG350, a
    panel-only overlay on its own DTB.)"""
    if dt.exist_node('/odroidgo3-joypad') or not dt.exist_node('/batlexp-joypad'):
        return
    dt.get_node('/batlexp-joypad').set_name('odroidgo3-joypad')
    args['logger'].info("BatleXP joypad read as /odroidgo3-joypad")


def make_dtbo(dtb_data, args):
    dt = fdt.parse_dtb(dtb_data)
    profile = 'rg351v' if 'SDRG351V' in args['flags'] else 'r36s'
    alias_batlexp_joypad(dt, args)

    # Vendor DTB structural validation. Bails out early with a single
    # actionable message instead of crashing somewhere deep with a stack
    # trace the user can't read.
    failure = validate_vendor_dtb(dt, profile)
    if failure:
        raise RuntimeError(failure)

    if profile == 'rg351v':
        return make_rg351v_dtbo(dt, args)
    if 'SDG350' in args['flags']:
        return make_rg351v_dtbo(dt, args, board='G350')

    symbols = dt.get_node('__symbols__')

    # Load the base DTB that matches the SUBDEVICE so the mirror pass at
    # the bottom of this function has a reference point to compare the
    # vendor tree against. base_dt may be None if the bundled DTBs aren't
    # available (legacy CLI invocation); in that case the old behaviour
    # is preserved end-to-end.
    base_dt = load_base_dtb(args)

    dsipath = symbols.get_property('dsi').value
    # panelpath is /dsi@ff450000/panel@0 on rk3326 and /dsi@fe060000/panel@0 on rk3566
    panelpath = dsipath + '/panel@0'
    panel = dt.get_node(panelpath)
    pdesc = panel_to_desc(panel, args)

    # remove empty lines as pyfdt does not like them
    pdesc = [ l for l in pdesc if l != '']

    panel_rst_gpio = panel.get_property('reset-gpios').data
    gpio_sym = [p.name for p in symbols.props if p.value == resolve_phandle(dt, panel_rst_gpio[0])][0]
    gpio_num = int(gpio_sym[4:])

    # create an overlay tree
    overlay = fdt.FDT()
    overlay.header.version = 17

    # ctx is populated as we allocate fragments; the anti-gap mirror pass
    # at the bottom uses it to write into the existing fragments instead
    # of opening new ones (avoids duplicate fragment confusion).
    ctx = {'user_panel_path': panelpath}

    panel_ovl = add_overlay(overlay, '/')
    panel_ovl_path = panel_ovl.path+'/__overlay__'+panelpath
    ctx['panel_ovl_path'] = panel_ovl_path
    # hp-det landing spot for boards that keep the base rk817-sound card.
    # The panel fragment targets /, so this needs no extra fragment. Set
    # before the Original short-circuit: the stock hp-det polarity varies
    # per board even where the rest of the base fits (issue #46).
    ctx['audio_fallback_ovl_path'] = panel_ovl.path + '/__overlay__/rk817-sound'
    # Built-in Wi-Fi supply, on the short-circuit too: a soldered Wi-Fi
    # chip is a per-board fact no base covers.
    ctx['wifi_ldo_ovl_path'] = panel_ovl.path + '/__overlay__' + _WIFI_LDO
    # The CPU table: also a per-board fact (the vendor's top speed).
    ctx['root_ovl_path'] = panel_ovl.path + '/__overlay__'
    overlay.set_property('compatible', 'archr,generic-dsi', path=panel_ovl_path)
    overlay.set_property('panel_description', pdesc, path=panel_ovl_path)
    if is_r46h_panel(panel):
        # Issue #93: an R45H-V22 froze at 1416/1512 MHz and ran at 1296 MHz
        # (DDR at 666 MHz); another owner only got a picture with Safe. The
        # page pre-selects Safe on this panel; the owner can still pick faster.
        args['cpu_suggest'] = 'safe'
        overlay.set_property('archr,init-in-video-mode', None, path=panel_ovl_path)
        # Its Wi-Fi hangs off LDO9, which the vendor DTB does not declare.
        set_wifi_ldo9(overlay, ctx)
        args['logger'].info("R45H/R46H: init in video mode (needs linux 26+), "
                            "LDO9 on at 3.3 V for Wi-Fi")
    if 'WL9' in args['flags']:
        # Issue #101 (R36XX-V31): the same case on boards whose stock DTB
        # ("fix by lxc", shared by many clones) has no LDO9 node at all; the
        # vendor bootloader leaves it on, ours does not. Opt-in only: on
        # other boards LDO9 feeds a camera or 1.1-1.5 V logic.
        set_wifi_ldo9(overlay, ctx)
        args['logger'].info("WL9: LDO9 on at 3.3 V for the built-in Wi-Fi")
    if 'DR90' in args['flags']:
        overlay.set_property('rotation', 90, path=panel_ovl_path)
    elif 'DR180' in args['flags']:
        overlay.set_property('rotation', 180, path=panel_ovl_path)
    elif 'DR270' in args['flags']:
        overlay.set_property('rotation', 270, path=panel_ovl_path)

    compat = dt.get_node('/').get_property('compatible').data[0]
    args['logger'].info(f"compatible {compat}")
    # Original-only short-circuit: the original kernel DTB (rk3326-odroid-go2)
    # already has the correct reset-gpios, power-supply and backlight wiring,
    # so the DTBO only needs panel description/timings/init-sequence.
    #
    # Gate by subdevice (passed as 'SDORIG' from generator.sh), NOT by vendor
    # compatible alone: several clone vendor DTBs (e.g. G80CA V1.2 04-22/04-23
    # Panel 8 and 9, G80C V1.1 Panel 9) ship with
    # `compatible = "rockchip,rk3326-odroidgo3-linux"` despite being clone
    # hardware. Trusting that string skipped the GPIO overrides on clones and
    # produced the "backlight on, no image" black screen on those boards.
    if 'SDORIG' in args['flags'] and 'odroidgo3' in compat:
        # Short-circuit path: kernel base DTB already has the correct
        # GPIO/panel wiring, no overlay edits needed beyond what we
        # already produced.
        #
        # NOTE: we used to swap the active sound card from `rk817-sound` to
        # `rk817-sound-spko-direct` on the NAm (no external amplifier) path.
        # That is now WRONG for the ArchR Soysauce base: it ships a single
        # `rk817-sound` node named "rk817_int" whose routing is already
        # "Speaker" -> "SPKO" (i.e. it IS the no-amp / SPKO-direct card, the
        # same node the Original uses with working audio), and it has NO
        # `rk817-sound-spko-direct` node. The old swap therefore disabled the
        # only real card and enabled a stub with just `status=okay` (no
        # compatible/codec/cpu), leaving the Soysauce with no ALSA card at
        # all. Leave the base `rk817-sound` enabled as-is.
        if 'NAm' in args['flags']:
            args['logger'].info("audio: NAm board, base rk817-sound (rk817_int) is already SPKO-direct, left enabled")
        # Run the mirror pass for the panel and hp-det slots; joypad and
        # codec are intentionally untouched on the odroidgo3 short-circuit
        # (those are exactly the surfaces the base already covers).
        mirror_anti_gap(base_dt, dt, overlay, ctx, args)
        # Tier 5 vbus must run on this path too: the Soysauce (odroidgo3 +
        # NAm) reaches make_dtbo only through this short-circuit, and the
        # dongle's host-power wiring lives entirely in its stock DTB.
        mirror_vbus(base_dt, dt, overlay, args)
        # The panel's standby pin is per board too (the V06's new panel).
        hold_panel_stbyb(dt, symbols, overlay, panel, args)
        if 'SDCLONE' in args['flags'] or 'ABs' in args['flags']:
            sc_jp = add_overlay(overlay, '&joypad')
            if 'SDCLONE' in args['flags']:
                clone_pad_identity(overlay, sc_jp, args)
            if 'ABs' in args['flags']:
                swap_a_b(overlay, sc_jp, args)
        if overlay.exist_node('__fixups__'):
            f = overlay.get_node('__fixups__'); overlay.remove_node('__fixups__'); overlay.add_item(f)
        if overlay.exist_node('__local_fixups__'):
            f = overlay.get_node('__local_fixups__'); overlay.remove_node('__local_fixups__'); overlay.add_item(f)
        return overlay.to_dtb()

    # The panel fragment targets /, so per-board nodes outside the panel
    # can merge through it without opening extra fragments. codec: the
    # rk817 speaker amp gate. Allocated only on this full path: the
    # SDORIG+odroidgo3 short-circuit above leaves the codec to the base.
    ctx['codec_ovl_path'] = panel_ovl.path + '/__overlay__/i2c@ff180000/pmic@20/codec'
    ctx['cloneled_ovl_path'] = panel_ovl.path + '/__overlay__/gpio-leds'
    # PMIC interrupt slot: the pmic node itself plus the base pmic-int
    # pinctrl group (base spells the node pmic-int, symbol pmic_int).
    ctx['pmic_ovl_path'] = panel_ovl.path + '/__overlay__/i2c@ff180000/pmic@20'
    ctx['pmic_int_pins_ovl_path'] = panel_ovl.path + '/__overlay__/pinctrl/pmic/pmic-int'

    # copy reset config
    pins_path = panel_ovl.path+'/__overlay__/pinctrl/gpio-lcd/lcd-rst'
    overlay.set_property('reset-gpios', [0xffffffff, panel_rst_gpio[1], panel_rst_gpio[2]], path=panel_ovl_path)
    add_fixup(overlay, gpio_sym, panel_ovl_path+':reset-gpios:0')
    overlay.set_property('rockchip,pins', [gpio_num, panel_rst_gpio[1], 0, 0xffffffff], path=pins_path)
    add_fixup(overlay, 'pcfg_pull_none', pins_path+':rockchip,pins:12')
    # power supply gpio fetch (some trees do not have power-supply prop)
    try:
        panel_ps = dt.get_node(resolve_phandle(dt, panel.get_property('power-supply').value))
        panel_ps_gpio = panel_ps.get_property('gpio').data
        gpio_sym = [p.name for p in symbols.props if p.value == resolve_phandle(dt, panel_ps_gpio[0])][0]
        gpio_num = int(gpio_sym[4:])
        # power supply reg
        panel_reg_path = panel_ovl.path+'/__overlay__/vcc18-lcd0'
        overlay.set_property('gpio', [0xffffffff, panel_ps_gpio[1], panel_ps_gpio[2]], path=panel_reg_path)
        add_fixup(overlay, gpio_sym, panel_reg_path+':gpio:0')
        # power supply pinctrl
        panel_ps_pin_path = panel_ovl.path+'/__overlay__/pinctrl/vcc18-lcd/vcc18-lcd-n'
        overlay.set_property('rockchip,pins', [gpio_num, panel_ps_gpio[1], 0, 0xffffffff], path=panel_ps_pin_path)
        add_fixup(overlay, 'pcfg_pull_none', panel_ps_pin_path+':rockchip,pins:12')
    except:
        pass
    # some devices (e.g. R36s clone) have enable-gpios defined
    try:
        panel_en_gpio = panel.get_property('enable-gpios').data
        gpio_sym = [p.name for p in symbols.props if p.value == resolve_phandle(dt, panel_en_gpio[0])][0]
        overlay.set_property('enable-gpios', [0xffffffff, panel_en_gpio[1], panel_en_gpio[2]], path=panel_ovl_path)
        add_fixup(overlay, gpio_sym, panel_ovl_path+':enable-gpios:0')
    except:
        pass

    # Soysauce Y3506 V04+/V05 boards have status LEDs on the panel
    # itself (red + blue1/blue2/green) used for battery/charging
    # indication. Tier 3 audit flagged these in 8 vendor DTBs. Without
    # propagation the LED GPIOs default to the bootloader state : on
    # most boards they end up "on", giving the user a permanent red
    # light that doesn't react to charging state. Each is a standard
    # <phandle pin flags> triple, same layout as reset-gpios.
    for led_prop in ('led-red-gpios', 'led-green-gpios',
                     'led-blue1-gpios', 'led-blue2-gpios'):
        if copy_gpio_prop(dt, symbols, overlay, panel, led_prop, panel_ovl_path):
            data = panel.get_property(led_prop).data
            args['logger'].info(f"panel {led_prop} pin={data[1]} flags={data[2]}")

    hold_panel_stbyb(dt, symbols, overlay, panel, args)


    # If the vendor DTB explicitly disables /adc-keys, mirror that decision
    # in the overlay. We deliberately do NOT treat "/adc-keys absent" as
    # MyMini hardware: most ArchR vendor DTBs are partial extractions that
    # don't ship that node even when the underlying board has K36-style
    # single-ADC sticks. Auto-detecting MyMini from absence broke input on
    # every K36 R36S in our 43-board set. Default is K36 unless JPmm is
    # explicitly requested or /adc-keys is present-but-disabled.
    need_adckeys_disable = False
    if dt.exist_node('/adc-keys'):
        adckeys_orig = dt.get_node('/adc-keys')
        adckeys_status = adckeys_orig.get_property('status')
        if (adckeys_status) and (adckeys_status.value == 'disabled'):
            need_adckeys_disable = True
    if need_adckeys_disable:
        noadck_ovl = add_overlay(overlay, '/')
        overlay.set_property('dtbo_comment', 'deliberately-disabled-adc-keys', path=noadck_ovl.path+'/__overlay__/adc-keys')
        overlay.set_property('status', 'disabled', path=noadck_ovl.path+'/__overlay__/adc-keys')
        args['logger'].info(f"disabled adc-keys")
        # TODO: extract GPIO keys from play_joystick.key-gpios[14..15]
        if dt.exist_node('/play_joystick'):
            add_gpio_vol_keys(dt, overlay, noadck_ovl)
    else:
        adck_ovl = add_overlay(overlay, '/')
        overlay.set_property('status', 'okay', path=adck_ovl.path+'/__overlay__/adc-keys')


    # joypad overlay always present to simplify different options
    jp_ovl = add_overlay(overlay, '&joypad')
    ctx['jp_ovl_path'] = jp_ovl.path + '/__overlay__'

    # If not explicitly specified, disabled adc-keys imply multi-adc MyMini-style joypad
    if 'JPk36' in args['flags']:
        pass
    elif ('JPmm' in args['flags']) or (need_adckeys_disable):
        args['logger'].info(f"My Mini joypad tweaks on {jp_ovl.path}")
        switch_joypad_to_mymini(overlay, jp_ovl)

    # Left stick was inverted by default, so invert inversion here
    if ('LSi' not in args['flags']) ^ (need_adckeys_disable):
        jp_ovl.set_property('invert-absx', 1)
        jp_ovl.set_property('invert-absy', 1)
        args['logger'].info(f"left stick un-inverted on {jp_ovl.path}")
    else:
        args['logger'].info(f"left stick left inverted")

    # If needed, invert right stick
    if 'RSi' in args['flags']:
        jp_ovl.set_property('invert-absrx', 1)
        jp_ovl.set_property('invert-absry', 1)
        args['logger'].info(f"invert right stick on {jp_ovl.path}")

    # The RGB10X pad keeps its own identity (retrogame_joypad_s1_f2, vendor
    # 0x484b): gamecontrollerdb and RetroArch carry lines for it. Vendor 1
    # gave it a GUID with no SDL line, and SDL took B for A (issue #88).
    if 'SDCLONE' in args['flags'] and not boots_rgb10x(args):
        clone_pad_identity(overlay, jp_ovl, args)

    if 'ABs' in args['flags']:
        swap_a_b(overlay, jp_ovl, args)

    # Propagate the vendor's joypad hardware wiring (amux pins, per-button
    # GPIOs, ADC tunings). Without this, clone and soysauce boards inherit
    # the "original" base layout and end up with controls all over the
    # place : see audit_all.py for the pin matrix across the 44 vendor
    # DTBs we ship.
    extract_joypad_wiring(dt, overlay, jp_ovl, args, symbols)


    try:
        snd = dt.get_node('/rk817-sound')

        # Vendor BSP DTBs use one of two names for the headphone
        # detection GPIO. Legacy Rockchip BSP 4.4 boards write
        # `hp-det-gpio`. Newer batches (including most Soysauce
        # variants generated from mainline-style DT) use the
        # canonical `simple-audio-card,hp-det-gpio`. Without
        # accepting both we silently skipped the audio block on V05.
        hpdet_prop = snd.get_property('hp-det-gpio')
        if hpdet_prop is None:
            hpdet_prop = snd.get_property('simple-audio-card,hp-det-gpio')
        if hpdet_prop is None:
            # Y3506 V04/V05 factory DTBs (R36S "r35s" BSP) don't put the
            # detect GPIO on the sound card at all: they ship a separate
            # BSP node /rk_headset (compatible "rockchip_headset") whose
            # headset_gpio carries the same <bank pin flags> triplet
            # (GPIO2_C6 on every sample we have). Fall back to it so
            # these boards generate instead of dying here.
            try:
                headset = dt.get_node('/rk_headset')
                hpdet_prop = headset.get_property('headset_gpio')
            except Exception:
                hpdet_prop = None
        if hpdet_prop is None:
            raise RuntimeError(
                "no hp-det-gpio on /rk817-sound and no /rk_headset node")
        hpdet = list(hpdet_prop.data)
        # Some vendor DTBs omit /pinctrl/headphone/hp-det entirely
        # because the kernel auto-binds via the codec phandle. We
        # tolerate that: if the pinctrl node is missing we skip the
        # bias-pull fixup; the codec still picks up the headphone
        # detection gpio from simple-audio-card,hp-det-gpio.
        try:
            hp_det = dt.get_node('/pinctrl/headphone/hp-det')
            hp_det_pins = list(hp_det.get_property('rockchip,pins').data)
            hp_det_pull_node = node_by_phandle(dt, hp_det_pins[3])
        except Exception:
            hp_det = None
            hp_det_pins = None
            hp_det_pull_node = None
        # resolve <0x6f> into '/pinctrl/gpio2@ff260000'
        hpdet_gpio_path = resolve_phandle(dt, hpdet[0])
        # find symbol 'gpio2' for path '/pinctrl/gpio2@ff260000'
        gpiosyms = [p.name for p in symbols.props if p.value == hpdet_gpio_path]
        if not gpiosyms:
            raise RuntimeError(f"hp-det gpio controller phandle {hpdet[0]} not in __symbols__")
        gpio_sym = gpiosyms[0]

        # on success, add overlay
        hpdet_ovl = add_overlay(overlay, '/')

        force_simple_audio_routing = ('SRs' in args['flags'])

        # A board with known audio options (BOARD_AUDIO_DEFAULTS) generated
        # with other ones: say so, for the log a report carries.
        known = board_defaults(dtb_data)
        if known is not None:
            want = sorted(f for f, on in known['flags'].items() if on)
            off = [f + (' off' if on else ' on') for f, on in sorted(known['flags'].items())
                   if on != (f in args['flags'])]
            args['logger'].info(f"audio: {known['board']} (#{known['issue']}) plays with "
                                f"{'+'.join(want) or 'no audio option'}"
                                + (f"; this overlay has {', '.join(off)}" if off else ""))

        # Detect amplifier GPIO. Direct `spk-con-gpio` on the sound node is
        # the legacy path. Newer R36S clones (post-2025-03-18 batches) wire
        # the amplifier through `rockchip,codec/spk-ctl-gpios` instead, so
        # we follow the codec phandle as a fallback.
        amp_gpio = None
        if not force_simple_audio_routing:
            if snd.exist_property('spk-con-gpio'):
                amp_gpio = snd.get_property('spk-con-gpio').data
            elif snd.exist_property('rockchip,codec'):
                snd_codec_ph = snd.get_property('rockchip,codec').value
                snd_codec_path = resolve_phandle(dt, snd_codec_ph)
                snd_codec = dt.get_node(snd_codec_path)
                if snd_codec.exist_property('spk-ctl-gpios'):
                    amp_gpio = snd_codec.get_property('spk-ctl-gpios').data
            elif 'SDCLONE' in args['flags']:
                # Clone stock DTBs with a plain simple-audio-card have no
                # rockchip,codec link, but still gate the amp with the
                # codec's spk-ctl-gpios (issue #35). The eeclone base
                # drives the amp from the simple-amplifier node, so that
                # line belongs there.
                stock_codec = _node_or_none(dt, '/i2c@ff180000/pmic@20/codec')
                spk_ctl = _prop_or_none(stock_codec, 'spk-ctl-gpios')
                if spk_ctl is not None:
                    amp_gpio = spk_ctl.data

        # Clone stocks with a multicodecs card gated by spk-con-gpio and a
        # codec with neither use-ext-amplifier nor spk-ctl-gpios wire the
        # speaker to the rk817 class-D SPKO: the amplified card feeds it from
        # HPOL/HPOR and it stays silent, the simple card plays it. Seen on
        # the V20 2551 (Arch-R#35) and on the rf3536k3ka clone (#51, #57,
        # also published as the #43 V12), where the amplified card had been
        # kept by mistake. AMP keeps the amplified card for a board that
        # turns out to need it.
        if amp_gpio is not None and 'SDCLONE' in args['flags'] \
                and snd.exist_property('spk-con-gpio'):
            stock_codec = _node_or_none(dt, '/i2c@ff180000/pmic@20/codec')
            if stock_codec is not None \
                    and not stock_codec.exist_property('use-ext-amplifier') \
                    and not stock_codec.exist_property('spk-ctl-gpios'):
                if 'AMP' in args['flags']:
                    args['logger'].info("audio: speaker on SPKO by the stock DTB, amplified card kept (AMP flag)")
                else:
                    amp_gpio = None
                    force_simple_audio_routing = True
                    args['logger'].info("audio: clone card spk-con-gpio, codec without use-ext-amplifier: "
                                        "speaker on SPKO, simple card (if it stays silent, generate again "
                                        "with 'Force amplified audio')")

        # ---------------------------------------------------------------
        # Pick one of three sound card variants exposed by the base DTS
        # (defined in rk3326-gameconsole-r36s.dts):
        #
        # 1. `rk817-sound-amplified`: external speaker amp gated by a
        #    discrete enable GPIO (R36S original, K36, most clones).
        #    Selected when vendor DTB declares `spk-con-gpio` (or its
        #    codec-side equivalent `spk-ctl-gpios`).
        # 2. `rk817-sound-simple`: external amp on a regulator without
        #    a GPIO gate. Selected via the SRs flag, since vendor DTBs
        #    cannot disambiguate this from "no amp at all".
        # 3. `rk817-sound-spko-direct`: speaker driven straight from
        #    the rk817 SPKO class-D output, no external amp. Kept for
        #    boards whose speaker really is on SPKO, but NOT used by the
        #    Y3506 Soysauce: that board's speaker is on the analog
        #    headphone output behind an external amp gated by the codec's
        #    spk-ctl-gpios (use_ext_amplifier), so it keeps the base
        #    rk817-sound card and lets the codec drive the amp. The NAm
        #    flag therefore means "keep base rk817-sound", not spko-direct
        #    (the Soysauce base does not even define a spko-direct node;
        #    swapping to it muted the speaker, see force_no_amp below).
        #
        # Vendor DTBs cannot be reliably auto-classified because the
        # R36S original BSP and the Y3506 BSP both publish identical
        # rk817-sound nodes (just Mic + Headphone, no Speaker widget,
        # no `spk-con-gpio`). The amp presence is a hardware fact, so
        # generator.sh tags soysauce boards with NAm and original /
        # clone boards default to amplified.
        force_no_amp = ('NAm' in args['flags'])

        if boots_rgb10x(args):
            # The RGB10X base has a single card, rk817-sound, with the
            # speaker on SPKO. The amplified and simple variants exist only
            # on the eeclone base: enabling one there makes an empty node,
            # and turning rk817-sound off left no card (issue #88). The
            # hp-det pin follows the stock DTB through the mirror pass.
            rk817_path = None
            args['logger'].info("audio: RGB10X base, keeping its rk817-sound card (speaker on SPKO)")
        elif force_no_amp:
            # NAm boards (Y3506 Soysauce) drive the loudspeaker through the
            # rk817 external amplifier gated by the codec's spk-ctl-gpios
            # (use_ext_amplifier), NOT the class-D SPKO. The base rk817-sound
            # card plus that codec flag already carry the routing, so keep the
            # base card and swap nothing. The old spko-direct swap enabled a
            # node the Soysauce base does not even define (it ships only
            # rk817-sound), creating an empty card that never registered, and
            # disabled the working one : the speaker stayed silent (no
            # soundcards). Confirmed on hardware: keeping base rk817-sound
            # lets the rk817_int card come up and the speaker play.
            rk817_path = None
            args['logger'].info("audio: NAm board, keeping base rk817-sound (codec use_ext_amplifier path)")
        elif amp_gpio:
            rk817_path = hpdet_ovl.path+'/__overlay__/rk817-sound-amplified'
            amp_gpio_sym = [p.name for p in symbols.props if p.value == resolve_phandle(dt, amp_gpio[0])][0]
            gpio_num = int(amp_gpio_sym[4:])
            args['logger'].info(f"audio: amplified variant (spk-con-gpio {amp_gpio_sym} {amp_gpio[1]})")

            amp_path = hpdet_ovl.path+'/__overlay__/audio-amplifier'
            overlay.set_property('enable-gpios', [0xffffffff, amp_gpio[1], amp_gpio[2]], path=amp_path)
            add_fixup(overlay, amp_gpio_sym, amp_path+':enable-gpios:0')

            amp_pc_path = hpdet_ovl.path+'/__overlay__/pinctrl/speaker/spk-amp-enable-h'
            overlay.set_property('rockchip,pins', [gpio_num, amp_gpio[1], 0, 0xffffffff], path=amp_pc_path)
            add_fixup(overlay, 'pcfg_pull_none', amp_pc_path+':rockchip,pins:12')
            # The amp node owns the gate now. The rk817 driver requests
            # spk-ctl-gpios whenever the codec carries it, so the codec
            # mirror must not copy it too: a second claim on the line
            # fails the amp probe with -EBUSY (issue #35).
            ctx['amp_owns_spk_ctl'] = True
        elif force_simple_audio_routing:
            rk817_path = hpdet_ovl.path+'/__overlay__/rk817-sound-simple'
            args['logger'].info("audio: simple variant (%s)" % ("SRs flag: external amp on regulator"
                                 if 'SRs' in args['flags'] else "speaker on the codec SPKO"))
        elif 'SDCLONE' in args['flags']:
            # Clone subdevice (rk3326-gameconsole-eeclone.dts) does NOT
            # include r3xs.dtsi, so there is no default `rk817-sound`
            # node already active in the base DTS : both `amplified`
            # and `simple` variants ship status="disabled". When the
            # vendor DTB doesn't expose an amp GPIO we have to enable
            # SOMETHING explicitly or `aplay -l` reports "no
            # soundcards" (issue #35). Amplified is the safe default:
            # the vast majority of R36S clones (V20 2024-05 onward)
            # carry an external amp gated by a GPIO line that just
            # isn't surfaced in the partial vendor DTB. Users on the
            # rare amp-less clones can pick a _SRs (simple) overlay
            # variant from the flasher.
            rk817_path = hpdet_ovl.path+'/__overlay__/rk817-sound-amplified'
            args['logger'].info("audio: amplified fallback (SDCLONE without detectable amp gpio : eeclone base has no default rk817-sound)")
        else:
            # No amp GPIO detected, no SRs flag, no NAm flag, and the
            # subdevice has a default rk817-sound active in its base
            # DTS (original / soysauce : via r3xs.dtsi). Keep that
            # default; previous behaviour preserved for everything
            # that already worked under RC-3.
            rk817_path = None
            args['logger'].info("audio: keeping default rk817-sound (amp routing from base DTS)")

        # If we picked an explicit variant (amplified/simple/spko-direct),
        # enable it AND disable the default rk817-sound so the kernel
        # never sees two simple-audio-card instances competing for the
        # rk817 codec / i2s pair. If rk817_path is None we keep the
        # base DTS sound card as-is.
        if rk817_path is not None:
            overlay.set_property('status', 'okay', path=rk817_path)
            default_path = hpdet_ovl.path + '/__overlay__/rk817-sound'
            overlay.set_property('status', 'disabled', path=default_path)
            # Remember the active variant path so the mirror pass can
            # check its hp-det-gpio against the base later.
            ctx['audio_ovl_path'] = rk817_path

            # Headphone-detect polarity needs to be inverted on a
            # handful of boards (HPi flag).
            if 'HPi' in args['flags']:
                hpdet[2] = 0 if hpdet[2] != 0 else 1
            overlay.set_property('simple-audio-card,hp-det-gpio',
                                 [0xffffffff, hpdet[1], hpdet[2]],
                                 path=rk817_path)
            add_fixup(overlay, gpio_sym, rk817_path+':simple-audio-card,hp-det-gpio:0')

            # Pinctrl override only when the vendor DTB actually defines
            # /pinctrl/headphone/hp-det. Boards without that node use
            # the base DTS pinctrl unchanged.
            if hp_det_pins is not None and hp_det_pull_node is not None:
                pins_path = hpdet_ovl.path+'/__overlay__/pinctrl/headphone/hp-det'
                overlay.set_property('rockchip,pins', hp_det_pins[0:3] + [0xffffffff], path=pins_path)
                if hp_det_pull_node.exist_property('bias-pull-down'):
                    add_fixup(overlay, 'pcfg_pull_down', pins_path+':rockchip,pins:12')
                else:
                    add_fixup(overlay, 'pcfg_pull_up', pins_path+':rockchip,pins:12')

            args['logger'].info(f"hp-det-gpio {gpio_sym} on {hpdet_ovl.path}")

    except Exception as e:
        import traceback
        args['logger'].info(f"audio block: {e}\n{traceback.format_exc()}")

        # Fallback for boards where the vendor DTB lacks `hp-det-gpio`
        # entirely (six Y3506 Soysauce V03/V04 batches). NAm boards drive
        # the speaker through the rk817 external amplifier via the codec's
        # spk-ctl-gpios (use_ext_amplifier), which the base rk817-sound card
        # already carries, so there is nothing to swap: keep the base card
        # enabled and let the codec drive the amp. (The old code swapped to
        # rk817-sound-spko-direct, a node the Soysauce base does not define,
        # which muted the speaker.)
        if 'NAm' in args['flags']:
            args['logger'].info("audio: NAm board, keeping base rk817-sound (no hp-det in vendor, codec use_ext_amplifier path)")

    # Tier 3: walk any remaining vendor properties we haven't already
    # handled and propagate them. Catches board-specific quirks (custom
    # rumble flags, exotic input properties, etc.) without us needing
    # to hardcode every possible vendor invention.
    auto_discover_custom(dt, overlay, panel_ovl, jp_ovl, args)

    # Tier 4: anti-gap mirror. Walks our slot table, compares each known
    # property between the base DTB and the vendor DTB, and emits a patch
    # for anything that diverges and isn't already covered by the passes
    # above. This is the LEGO-fit check: every slot of the base receptacle
    # is verified to receive a value from the user's hardware.
    mirror_anti_gap(base_dt, dt, overlay, ctx, args)

    # Tier 5: translate the stock DTB's USB host-power (vbus) wiring so a
    # Wi-Fi dongle works in host mode. The base ships the OTG controller as
    # an "open switch" with no vbus; the per-board vbus subtree (vcc_host
    # regulator or rk817 OTG_SWITCH + extcon) comes from the user's stock DTB.
    mirror_vbus(base_dt, dt, overlay, args)

    # Tier 5b: the R36H battery curve on the RGB10X base (B10X, #88).
    r36h_battery(overlay, args)

    # Tier 6: internal WiFi hardware variants. RK915 also follows the
    # stock DTB, for boards that declare the module without the option.
    rk915 = resolve_rk915(base_dt, dt, args)
    if rk915 is not None:
        add_rk915_sdio_wifi(overlay, args, rk915['power'], rk915['wake'])
    if 'USBMUX' in args['flags']:
        add_usb_wifi_mux(overlay, args)

    # Move fixups to the very end (if any)
    if overlay.exist_node('__fixups__'):
        fixups = overlay.get_node('__fixups__')
        overlay.remove_node('__fixups__')
        overlay.add_item(fixups)

    if overlay.exist_node('__local_fixups__'):
        fixups = overlay.get_node('__local_fixups__')
        overlay.remove_node('__local_fixups__')
        overlay.add_item(fixups)

    # send the overlay to output
    return overlay.to_dtb()


if __name__ == "__main__":
    import argparse, logging
    logging.basicConfig(level=logging.INFO)
    logger = logging.getLogger("dtbo")

    parser = argparse.ArgumentParser(description="Generate a dtbo from a stock dtb")
    parser.add_argument(dest="src", help="input stock dtb path", metavar="/path/to/stock.dtb")
    parser.add_argument(dest="opts", help="dtbo options", nargs='?', metavar="LSi-HPi", default="")
    parser.add_argument("-o", "--output", help="output (dtbo) path")
    parser.add_argument("--keep-base", default="", metavar="KEY[,KEY]",
                        help="divergences to leave on the ArchR value (keys as --list prints them)")
    parser.add_argument("--list", action="store_true",
                        help="print where the ArchR base and the stock DTB disagree, then exit")
    parser.add_argument("--safe-cpu", action="store_true",
                        help="cap the processor at 1296 MHz (1.35 V), for a weak chip that "
                             "freezes at boot or under load whatever table it gets")
    parser.add_argument("--stock-cpu", action="store_true",
                        help="use the stock DTB's processor speed (cpu-opp), for a console that "
                             "restarts or freezes; the ArchR speed is the default")
    args = parser.parse_args()

    with open(args.src, 'rb') as f:
        content = f.read()

    flags = args.opts.split('-')
    flags = [ f for f in flags if f != '']
    keep_base = {k for k in args.keep_base.split(',') if k}
    if not args.stock_cpu:
        keep_base.add('cpu-opp')
    if args.safe_cpu:
        keep_base.add('cpu-safe')
    opts ={'flags': flags, 'logger': logger, 'keep_base': keep_base}
    dtbo = make_dtbo(content, opts)

    if args.list:
        for d in opts.get('divergences', []):
            mark = 'archr' if d['key'] in keep_base else 'stock'
            if d['key'] == 'cpu-opp' and 'cpu-safe' in keep_base:
                mark = f'safe {SAFE_CPU_HZ // 1000000} MHz'
            print(f"{d['key']}\t{d['what']}\tarchr: {d['base']}\tstock: {d['vendor']}\t[{mark}]")
        sys.exit(0)

    if args.output:
        with open(args.output, 'wb') as f:
            f.write(dtbo)
    else:
        sys.stdout.buffer.write(dtbo)
