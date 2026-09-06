"""Coordinate-mapping tests.

The ``c_desktop`` fixture below uses values measured on a real Hyprland 0.56.2
session (Omarchy 4.0.1): a 2560x1600 panel at scale 1.6 whose logical origin is
(3440, 172) — a non-zero origin produced by a previously-attached ultrawide.
The live virtual-pointer verification on that machine produced the exact
global coordinates asserted in ``test_live_measured_pointer_mapping``.
"""

from __future__ import annotations

import math

import pytest

from astra_linux_agent.desktop.coordinates import CoordinateMapper, UnmappedPointError
from astra_linux_agent.desktop.model import CaptureFrame, Monitor
from astra_linux_agent.geometry import Point, Rect


def mon(
    name: str,
    x: float,
    y: float,
    lw: float,
    lh: float,
    scale: float,
    *,
    transform: int = 0,
    disabled: bool = False,
    virtual: bool = False,
) -> Monitor:
    if transform in (1, 3, 5, 7):
        px, py = round(lh * scale), round(lw * scale)
    else:
        px, py = round(lw * scale), round(lh * scale)
    return Monitor(
        name=name,
        monitor_id=abs(hash(name)) % 1000,
        logical=Rect(x, y, lw, lh),
        pixel_width=px,
        pixel_height=py,
        scale=scale,
        transform=transform,
        disabled=disabled,
        is_virtual=virtual,
    )


def frame_for(m: Monitor, capture_scale: float, transmit_scale: float = 1.0) -> CaptureFrame:
    iw = round(m.logical.width * capture_scale)
    ih = round(m.logical.height * capture_scale)
    return CaptureFrame(
        png=b"",
        image_width=iw,
        image_height=ih,
        source_rect=m.logical,
        capture_scale=capture_scale,
        target="monitor",
        monitor_name=m.name,
        transmit_scale=transmit_scale,
        transform=m.transform,
    )


C_DESKTOP = mon("HDMI-A-2", 3440, 172, 1600, 1000, 1.6)


# ----------------------------------------------------------------- single head


def test_single_monitor_identity_capture():
    """grim -s 1 gives 1 image px per logical unit."""
    m = mon("DP-1", 0, 0, 1920, 1080, 1.0)
    mp = CoordinateMapper([m])
    f = frame_for(m, capture_scale=1.0)
    assert f.image_width == 1920 and f.image_height == 1080
    assert mp.image_to_logical(0, 0, f) == Point(0, 0)
    assert mp.image_to_logical(960, 540, f) == Point(960, 540)


def test_fractional_scale_native_capture():
    """Default grim capture of a 1.6x monitor is 2560x1600 device px."""
    mp = CoordinateMapper([C_DESKTOP])
    f = frame_for(C_DESKTOP, capture_scale=1.6)
    assert (f.image_width, f.image_height) == (2560, 1600)
    # Image centre maps to monitor centre in global logical space.
    assert mp.image_to_logical(1280, 800, f) == Point(3440 + 800, 172 + 500)
    # Image origin maps to the monitor's logical origin, not (0, 0).
    assert mp.image_to_logical(0, 0, f) == Point(3440, 172)


def test_fractional_scale_logical_capture():
    """grim -s 1 on the same monitor yields 1600x1000."""
    mp = CoordinateMapper([C_DESKTOP])
    f = frame_for(C_DESKTOP, capture_scale=1.0)
    assert (f.image_width, f.image_height) == (1600, 1000)
    assert mp.image_to_logical(800, 500, f) == Point(4240, 672)


def test_roundtrip_is_lossless():
    mp = CoordinateMapper([C_DESKTOP])
    for cs in (1.0, 1.6, 2.0):
        for ts in (1.0, 0.5, 0.75):
            f = frame_for(C_DESKTOP, cs, ts)
            for px, py in ((0, 0), (37, 91), (500, 400)):
                lg = mp.image_to_logical(px, py, f)
                back = mp.logical_to_image(lg, f)
                assert back.x == pytest.approx(px, abs=1e-6)
                assert back.y == pytest.approx(py, abs=1e-6)


# ------------------------------------------------------------- downscaled image


def test_resized_screenshot_before_transmission():
    """A 2560x1600 capture sent to the model at 1280x800 still clicks true."""
    mp = CoordinateMapper([C_DESKTOP])
    f = frame_for(C_DESKTOP, capture_scale=1.6, transmit_scale=0.5)
    assert (f.transmitted_width, f.transmitted_height) == (1280, 800)
    # The model clicks the centre of what it sees.
    assert mp.image_to_logical(640, 400, f) == Point(4240, 672)
    # And the far corner: 1279 transmitted px -> 2558 image px -> 1598.75 logical.
    far = mp.image_to_logical(1279, 799, f)
    assert far.x == pytest.approx(3440 + 1598.75)
    assert far.y == pytest.approx(172 + 998.75)


def test_plan_transmit_scale():
    assert CoordinateMapper.plan_transmit_scale(2560, 1600, None) == 1.0
    assert CoordinateMapper.plan_transmit_scale(2560, 1600, 4000) == 1.0
    assert CoordinateMapper.plan_transmit_scale(2560, 1600, 1280) == pytest.approx(0.5)
    assert CoordinateMapper.plan_transmit_scale(1000, 3000, 1500) == pytest.approx(0.5)


# ---------------------------------------------------------------- multi monitor


def test_multi_monitor_negative_origin():
    left = mon("DP-2", -1920, 0, 1920, 1080, 1.0)
    right = mon("DP-1", 0, 0, 2560, 1440, 1.0)
    mp = CoordinateMapper([left, right])
    assert mp.monitor_for_point(Point(-100, 500)) is left
    assert mp.monitor_for_point(Point(100, 500)) is right
    # Boundary is half-open: x=0 belongs to the right monitor.
    assert mp.monitor_for_point(Point(0, 0)) is right
    assert mp.monitor_for_point(Point(-1, 0)) is left
    assert mp.layout_bounds() == Rect(-1920, 0, 4480, 1440)


def test_multi_monitor_mixed_scales():
    hidpi = mon("eDP-1", 0, 0, 1920, 1200, 2.0)
    lodpi = mon("HDMI-A-1", 1920, 0, 1920, 1080, 1.0)
    mp = CoordinateMapper([hidpi, lodpi])
    fh = frame_for(hidpi, capture_scale=2.0)
    fl = frame_for(lodpi, capture_scale=1.0)
    assert (fh.image_width, fh.image_height) == (3840, 2400)
    assert (fl.image_width, fl.image_height) == (1920, 1080)
    assert mp.image_to_logical(3838, 0, fh) == Point(1919, 0)
    assert mp.image_to_logical(0, 0, fl) == Point(1920, 0)


def test_point_off_all_monitors_clamps_or_raises():
    m = mon("DP-1", 0, 0, 1920, 1080, 1.0)
    mp = CoordinateMapper([m])
    with pytest.raises(UnmappedPointError):
        mp.resolve_pointer_target(Point(5000, 5000), clamp=False)
    t = mp.resolve_pointer_target(Point(5000, 5000), clamp=True)
    assert t.monitor is m
    assert t.global_point == Point(1919, 1079)
    assert t.x / t.x_extent * 1920 == pytest.approx(1919.5, abs=1e-6)
    assert t.y / t.y_extent * 1080 == pytest.approx(1079.5, abs=1e-6)


def test_disabled_monitor_is_ignored():
    off = mon("DP-3", 0, 0, 1920, 1080, 1.0, disabled=True)
    on = mon("DP-1", 1920, 0, 1920, 1080, 1.0)
    mp = CoordinateMapper([off, on])
    assert mp.monitor_for_point(Point(100, 100)) is None
    assert mp.nearest_monitor(Point(100, 100)) is on
    assert mp.layout_bounds() == Rect(1920, 0, 1920, 1080)


# -------------------------------------------------------------------- rotation


def test_rotated_output_logical_axes_are_swapped():
    """A 1080x1920-mode panel rotated 90 deg presents as 1920x1080 logical."""
    rot = mon("DP-4", 0, 0, 1920, 1080, 1.0, transform=1)
    assert (rot.pixel_width, rot.pixel_height) == (1080, 1920)
    mp = CoordinateMapper([rot])
    f = frame_for(rot, capture_scale=1.0)
    # grim captures in display orientation, so the image is 1920x1080.
    assert (f.image_width, f.image_height) == (1920, 1080)
    assert mp.image_to_logical(960, 540, f) == Point(960, 540)
    assert CoordinateMapper.native_capture_scale(rot) == pytest.approx(1.0)


def test_inconsistent_frame_is_rejected():
    """A backend handing us a pre-transform buffer must fail loudly."""
    m = mon("DP-1", 0, 0, 1920, 1080, 1.0)
    mp = CoordinateMapper([m])
    bad = CaptureFrame(
        png=b"",
        image_width=1080,  # axes not swapped -> inconsistent
        image_height=1920,
        source_rect=m.logical,
        capture_scale=1.0,
        target="monitor",
    )
    with pytest.raises(ValueError, match="inconsistent"):
        mp.image_to_logical(10, 10, bad)


# --------------------------------------------------------------------- headless


def test_headless_output_behaves_like_any_other():
    real = mon("HDMI-A-2", 3440, 172, 1600, 1000, 1.6)
    head = mon("HEADLESS-2", 0, 0, 1920, 1080, 1.0, virtual=True)
    mp = CoordinateMapper([real, head])
    assert mp.monitor_for_point(Point(10, 10)) is head
    t = mp.resolve_pointer_target(Point(960, 540))
    assert t.monitor is head
    assert t.global_point == Point(960, 540)
    k = CoordinateMapper.POINTER_SUBSTEPS
    assert (t.x, t.y, t.x_extent, t.y_extent) == (
        960 * k + k // 2,
        540 * k + k // 2,
        1920 * k,
        1080 * k,
    )


# ----------------------------------------------------- window-relative captures


def test_window_relative_capture():
    mp = CoordinateMapper([C_DESKTOP])
    win = Rect(4247, 210, 381, 950)
    f = CaptureFrame(
        png=b"",
        image_width=int(381 * 1.6),
        image_height=int(950 * 1.6),
        source_rect=win,
        capture_scale=1.6,
        target="window",
        monitor_name="HDMI-A-2",
        window_handle="w1",
    )
    assert mp.image_to_logical(0, 0, f) == Point(4247, 210)
    got = mp.image_to_logical(304, 760, f)
    assert got.x == pytest.approx(4247 + 190, abs=0.5)
    assert got.y == pytest.approx(210 + 475, abs=0.5)


# --------------------------------------------- live-measured pointer arithmetic


@pytest.mark.parametrize(
    ("rel_x", "rel_y", "gx", "gy"),
    [
        (800, 500, 4240, 672),
        (0, 0, 3440, 172),
        (1599, 999, 5039, 1171),
        (400, 250, 3840, 422),
    ],
)
def test_live_measured_pointer_mapping(rel_x, rel_y, gx, gy):
    """Replays the exact values observed from a live Hyprland 0.56.2 session."""
    mp = CoordinateMapper([C_DESKTOP])
    t = mp.resolve_pointer_target(Point(gx, gy))
    # The compositor maps x/x_extent across the output: we aim at the pixel centre,
    # so float truncation always lands on the intended pixel.
    assert t.x / t.x_extent * 1600 == pytest.approx(rel_x + 0.5, abs=1e-6)
    assert t.y / t.y_extent * 1000 == pytest.approx(rel_y + 0.5, abs=1e-6)
    assert math.floor(t.x / t.x_extent * 1600) == rel_x
    assert math.floor(t.y / t.y_extent * 1000) == rel_y
    assert t.global_point == Point(gx, gy)


def test_pointer_target_never_truncates_short():
    """Every pixel of a 3440x1440 output must map to itself after float truncation."""
    m = mon("DP-5", 0, 0, 3440, 1440, 1.0)
    mp = CoordinateMapper([m])
    for px in (0, 1, 91, 241, 1044, 2028, 2029, 3439):
        t = mp.resolve_pointer_target(Point(px, px % 1440))
        assert math.floor(t.x / t.x_extent * 3440) == px
        assert math.floor(t.y / t.y_extent * 1440) == px % 1440
