#!/usr/bin/env python3
"""Measure latencies on a live Hyprland session (read-mostly; restores cursor).

Usage: python scripts/benchmark.py [--samples N] [--monitor NAME] [--pointer]
``--pointer`` moves the real cursor (and restores it) to measure input latency.
Prints a Markdown table; numbers feed docs/benchmarks.md.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import time

from astra_linux_agent.desktop.coordinates import CoordinateMapper
from astra_linux_agent.desktop.hyprland import HyprlandBackend
from astra_linux_agent.desktop.observe import DesktopObserver, GrimCapture, ObserveOptions
from astra_linux_agent.geometry import Point
from astra_linux_agent.runtime.bootstrap import ensure_wayland_env


def stats(name: str, xs: list[float]) -> str:
    xs = sorted(xs)
    med = statistics.median(xs)
    p95 = xs[min(len(xs) - 1, round(0.95 * (len(xs) - 1)))]
    return f"| {name} | {len(xs)} | {med:.1f} | {p95:.1f} | {xs[0]:.1f} | {xs[-1]:.1f} |"


async def main(a: argparse.Namespace) -> None:
    ensure_wayland_env()
    be = HyprlandBackend()
    cap = GrimCapture()
    obs = DesktopObserver(be, cap, default_monitor=a.monitor)
    mons = await obs.monitors()
    mon = next((m for m in mons if m.name == a.monitor), None) or next(m for m in mons if m.focused)
    rows = ["| measurement | n | median ms | p95 ms | min | max |", "|---|---|---|---|---|---|"]

    async def timed(fn, n):
        out = []
        for _ in range(n):
            t = time.monotonic()
            await fn()
            out.append((time.monotonic() - t) * 1000)
        return out

    rows.append(
        stats(
            "hyprland IPC `j/monitors`",
            await timed(lambda: be.ipc.request_json("monitors"), a.samples),
        )
    )
    rows.append(
        stats(
            "hyprland IPC `j/clients`",
            await timed(lambda: be.ipc.request_json("clients"), a.samples),
        )
    )
    rows.append(
        stats(
            "structured observe (no pixels)",
            await timed(
                lambda: obs.observe(ObserveOptions(monitor=mon.name, include_frame=False)),
                a.samples,
            ),
        )
    )
    rows.append(
        stats(
            f"grim {mon.name} native {mon.pixel_width}x{mon.pixel_height} (png level 1)",
            await timed(lambda: cap.capture_monitor(mon), max(3, a.samples // 2)),
        )
    )
    rows.append(
        stats(
            f"grim {mon.name} logical scale 1 ({int(mon.logical.width)}x{int(mon.logical.height)})",
            await timed(lambda: cap.capture_monitor(mon, scale=1.0), max(3, a.samples // 2)),
        )
    )
    rows.append(
        stats(
            "observe() with frame, max_dimension=1400",
            await timed(
                lambda: obs.observe(ObserveOptions(monitor=mon.name, max_dimension=1400)),
                max(3, a.samples // 2),
            ),
        )
    )
    rows.append(
        stats(
            "wait_stable (idle desktop, quiet 200 ms)",
            await timed(lambda: obs.wait_stable(timeout=2.0, quiet_ms=200, monitor=mon.name), 5),
        )
    )

    # event round trip: dispatch a harmless custom event and time its arrival on socket2
    async def event_rt() -> None:
        exp = await be.expect("custom", data="astra-bench")
        if await be.ipc.uses_lua_parser():
            await be.ipc.lua('hl.dispatch(hl.dsp.event("astra-bench"))')
        else:
            await be.ipc.request("dispatch event astra-bench")
        if await exp.wait(2.0) is None:
            raise RuntimeError("custom event not received")

    with_events = await timed(event_rt, a.samples)
    rows.append(stats("compositor event round trip (dispatch → socket2)", with_events))

    if a.pointer:
        from astra_linux_agent.desktop.wayland import VirtualPointer, WaylandClient

        orig = (await be.cursor()).position
        mapper = CoordinateMapper(mons)
        wl = WaylandClient.connect()
        vp = VirtualPointer.create(wl, output=wl.output_by_connector(mon.name))
        hits = 0
        lat = []
        import random

        rnd = random.Random(1)
        for _ in range(a.samples):
            gx = mon.logical.x + rnd.randrange(0, int(mon.logical.width))
            gy = mon.logical.y + rnd.randrange(0, int(mon.logical.height))
            t = mapper.resolve_pointer_target(Point(gx, gy))
            t0 = time.monotonic()
            vp.move_to(t.x, t.y, t.x_extent, t.y_extent)
            got = (await be.cursor()).position
            lat.append((time.monotonic() - t0) * 1000)
            if got != t.global_point:
                await asyncio.sleep(0.02)
                again = (await be.cursor()).position
                print(
                    f"  miss: target={t.global_point} got={got} after-20ms={again} rel=({t.x},{t.y}) extent=({t.x_extent},{t.y_extent})"
                )
                got = again
            hits += got == t.global_point
        rows.append(stats("pointer move + IPC readback", lat))
        rows.append(f"| pointer placement exact | {a.samples} | {hits}/{a.samples} exact | | | |")
        vp.destroy()
        wl.close()
        await be.move_cursor(orig)
    print("\n".join(rows))
    await be.aclose()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--samples", type=int, default=10)
    p.add_argument("--monitor")
    p.add_argument("--pointer", action="store_true")
    asyncio.run(main(p.parse_args()))
