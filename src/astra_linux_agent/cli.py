"""``astra-agent`` command line.

The important subcommand is ``mcp``: it is what Codex launches.  Everything
else is for humans — checking the install, taking a screenshot, managing
the headless output, explaining policy decisions, and the emergency stop.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .config import AgentConfig, ConfigError, default_config_path, example_config, load_config


def _cfg(args: argparse.Namespace) -> AgentConfig:
    try:
        cfg = load_config(Path(args.config) if args.config else None)
    except ConfigError as e:
        sys.exit(f"config error: {e}")
    if getattr(args, "stage", None):
        cfg.stage = args.stage
    if getattr(args, "monitor", None):
        cfg.display.monitor = args.monitor
    return cfg


# ----------------------------------------------------------------------------- mcp
def cmd_mcp(args: argparse.Namespace) -> int:
    from .mcp.server import serve_stdio
    from .router.mcp_bridge import ElicitationConfirmation, RouterToolProvider
    from .runtime.bootstrap import BootstrapError, build_stack, configure_logging

    configure_logging(args.verbose)
    cfg = _cfg(args)

    async def main() -> int:
        try:
            stack = await build_stack(cfg, confirmation=ElicitationConfirmation())
        except BootstrapError as e:
            print(f"astra-agent: {e}", file=sys.stderr)
            return 2
        for n in stack.notes:
            print(f"astra-agent: {n}", file=sys.stderr)
        provider = RouterToolProvider(stack.router, cfg)
        try:
            await serve_stdio(
                provider,
                name=cfg.codex.server_name,
                version=__version__,
                instructions=INSTRUCTIONS.format(stage=cfg.stage),
                include_structured_content=cfg.codex.include_structured_content,
                call_timeout=cfg.runtime.tool_timeout_s,
            )
        finally:
            await stack.aclose()
        return 0

    return asyncio.run(main())


INSTRUCTIONS = """astra-linux-agent gives you eyes and hands on a Linux Wayland desktop, behind a policy engine.
Access stage: {stage}. Prefer semantic tools over pixels: desktop_state / desktop_focus_window / desktop_launch /
browser_* / fs_* / git_* before clicking. Use computer_screenshot to look; pointer coordinates are pixels of the
LAST screenshot. Every computer_* action returns a fresh screenshot and DESKTOP_STATE. Denied actions explain why;
do not retry them via another route (typing a shell command into a terminal is judged as that command)."""


# ----------------------------------------------------------------------------- doctor
def cmd_doctor(args: argparse.Namespace) -> int:
    from .runtime.bootstrap import detect_compositor, ensure_wayland_env

    ensure_wayland_env()
    ok = True

    def row(good: bool | None, label: str, detail: str = "") -> None:
        nonlocal ok
        mark = "OK  " if good else ("WARN" if good is None else "FAIL")
        if good is False:
            ok = False
        print(f"  {mark}  {label}" + (f": {detail}" if detail else ""))

    print(f"astra-linux-agent {__version__} doctor")
    row(
        os.environ.get("XDG_SESSION_TYPE") == "wayland" or bool(os.environ.get("WAYLAND_DISPLAY")),
        "Wayland session",
        os.environ.get("WAYLAND_DISPLAY", "WAYLAND_DISPLAY unset"),
    )
    comp = detect_compositor()
    row(comp == "hyprland", "compositor", comp)
    if comp == "hyprland":
        try:
            from .desktop.hyprland import HyprlandBackend

            async def probe() -> str:
                be = HyprlandBackend()
                v = await be.version()
                mons = await be.monitors()
                lua = await be.ipc.uses_lua_parser()
                await be.aclose()
                return (
                    f"Hyprland {v}, {len(mons)} monitor(s): "
                    + ", ".join(
                        f"{m.name} {int(m.logical.width)}x{int(m.logical.height)}@{m.scale:g}"
                        for m in mons
                    )
                    + f" (config parser: {'lua' if lua else 'classic'})"
                )

            row(True, "Hyprland IPC", asyncio.run(probe()))
        except Exception as e:  # pragma: no cover - live only
            row(False, "Hyprland IPC", str(e))
    for tool, why in (("grim", "screenshots"), ("wl-copy", "clipboard"), ("wl-paste", "clipboard")):
        row(bool(shutil.which(tool)), f"{tool} ({why})", shutil.which(tool) or "not found")
    for tool in ("wtype", "ydotool"):
        row(
            None if not shutil.which(tool) else True,
            f"{tool} (optional input fallback)",
            shutil.which(tool) or "not installed",
        )
    try:
        from .desktop.wayland import WaylandClient

        with WaylandClient.connect() as wl:
            vp = wl.find_global("zwlr_virtual_pointer_manager_v1")
            vk = wl.find_global("zwp_virtual_keyboard_manager_v1")
            row(
                vp is not None,
                "zwlr_virtual_pointer_manager_v1 (unprivileged pointer)",
                f"v{vp.version}" if vp else "not advertised",
            )
            row(
                vk is not None,
                "zwp_virtual_keyboard_manager_v1 (unprivileged keyboard)",
                f"v{vk.version}" if vk else "not advertised",
            )
            row(True, "wl_outputs", ", ".join(o.connector or "?" for o in wl.outputs.values()))
    except Exception as e:  # pragma: no cover - live only
        row(False, "Wayland connection", str(e))
    codex = shutil.which("codex")
    row(
        bool(codex),
        "codex CLI",
        codex or "not found — install Codex and run `codex login` (Sign in with ChatGPT)",
    )
    if codex:
        try:
            st = subprocess.run(
                [codex, "login", "status"], capture_output=True, text=True, timeout=20
            )
            text = (st.stdout + st.stderr).strip()
            row(
                "chatgpt" in text.lower(), "codex auth", text.splitlines()[0] if text else "unknown"
            )
        except Exception as e:  # pragma: no cover
            row(None, "codex auth", str(e))
        try:
            lst = subprocess.run([codex, "mcp", "list"], capture_output=True, text=True, timeout=20)
            registered = "astra" in lst.stdout
            row(
                True if registered else None,
                "codex MCP registration",
                "registered" if registered else "run `astra-agent codex install`",
            )
        except Exception:  # pragma: no cover
            pass
    for d in ("hyprmoncfgd", "kanshi"):
        if _proc(d):
            row(
                None,
                f"monitor-profile daemon {d}",
                "running — headless output mode needs it paused (see docs/headless.md)",
            )
    row(
        True if not os.environ.get("OPENAI_API_KEY") else None,
        "no OPENAI_API_KEY in environment",
        "this project never uses the OpenAI API",
    )
    p = default_config_path()
    row(
        True if p.exists() else None,
        "config file",
        str(p)
        if p.exists()
        else f"{p} (missing; defaults = observe-only). `astra-agent config init`",
    )
    print("result:", "OK" if ok else "PROBLEMS FOUND")
    return 0 if ok else 1


def _proc(name: str) -> bool:
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                if (p / "comm").read_text().strip() == name:
                    return True
            except OSError:
                pass
    return False


# ----------------------------------------------------------------------------- observe
def cmd_observe(args: argparse.Namespace) -> int:
    from .desktop.observe import ObserveOptions
    from .runtime.bootstrap import build_stack

    cfg = _cfg(args)

    async def main() -> int:
        stack = await build_stack(cfg)
        try:
            opts = ObserveOptions(
                monitor=cfg.display.monitor,
                max_dimension=cfg.display.max_dimension,
                include_frame=bool(args.out),
            )
            obs = await stack.observer.observe(opts)
            if args.out and obs.frame:
                Path(args.out).write_bytes(obs.frame.png)
                print(
                    f"wrote {args.out} ({obs.frame.image_width}x{obs.frame.image_height})",
                    file=sys.stderr,
                )
            print(json.dumps(obs.to_model_json(), indent=None if args.compact else 2))
        finally:
            await stack.aclose()
        return 0

    return asyncio.run(main())


# ----------------------------------------------------------------------------- stop / resume
def cmd_stop(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    p = cfg.stop_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(args.reason or "manual stop\n")
    print(
        f"EMERGENCY STOP engaged ({p}). All non-observe actions are denied until `astra-agent resume`."
    )
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    p = cfg.stop_file()
    if p.exists():
        p.unlink()
        print("emergency stop released")
    else:
        print("emergency stop was not engaged")
    ht = p.parent / "HUMAN_TAKEOVER"
    if ht.exists():
        ht.unlink()
        print("human-takeover flag cleared")
    return 0


# ----------------------------------------------------------------------------- headless
def cmd_headless(args: argparse.Namespace) -> int:
    from .runtime.bootstrap import ensure_headless, make_backend

    cfg = _cfg(args)

    async def main() -> int:
        be = make_backend(cfg)
        try:
            if args.action == "create":
                cfg.display.headless.enabled = True
                if args.allow_daemon:
                    cfg.display.headless.allow_monitor_daemon = True
                notes: list[str] = []
                mon = await ensure_headless(cfg, be, notes)
                print("\n".join(notes) or f"output {mon.name if mon else '?'} ready")
                if mon:
                    print(
                        json.dumps(
                            {
                                "name": mon.name,
                                "logical": list(mon.logical.as_int_tuple()),
                                "workspace": mon.active_workspace_id,
                            }
                        )
                    )
            else:
                await be.remove_virtual_output(cfg.display.headless.name)
                print(f"removed output {cfg.display.headless.name}")
        finally:
            await be.aclose()
        return 0

    return asyncio.run(main())


# ----------------------------------------------------------------------------- policy explain
def cmd_policy(args: argparse.Namespace) -> int:
    from .policy import Intent, Lane, RuleSet, infer_from_typed_text

    cfg = _cfg(args)
    roots: list[str | Path] = [str(Path(r).expanduser()) for r in cfg.policy.workspace_roots]
    rules = (
        RuleSet.from_toml(Path(cfg.policy.rules_file).expanduser(), workspace_roots=roots)
        if cfg.policy.rules_file
        else RuleSet.default(workspace_roots=roots)
    )
    if args.typed is not None:
        intent = infer_from_typed_text(args.typed, args.app or "kitty", args.title or "~")
    elif args.shell is not None:
        import shlex

        intent = Intent(
            "shell.run",
            Lane.SHELL,
            details={"argv": shlex.split(args.shell), "commands": [shlex.split(args.shell)]},
            raw=args.shell,
        )
    else:
        intent = Intent(args.action, Lane(args.lane), args.resource, {})
    rule = rules.find(intent)
    print(
        json.dumps(
            {
                "intent": {
                    "action": intent.action,
                    "lane": intent.lane.value,
                    "resource": intent.resource,
                    "details": intent.details,
                },
                "rule": rule.id,
                "level": int(rule.level),
                "decision": rule.decision.value,
                "never_grantable": getattr(rule, "never_grantable", False),
            },
            indent=2,
            default=str,
        )
    )
    return 0


# ----------------------------------------------------------------------------- config / codex
def cmd_config(args: argparse.Namespace) -> int:
    p = Path(args.config) if args.config else default_config_path()
    if p.exists() and not args.force:
        sys.exit(f"{p} exists (use --force to overwrite)")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(example_config())
    print(f"wrote {p}")
    return 0


def cmd_codex(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    codex = shutil.which("codex")
    if not codex:
        sys.exit(
            "codex CLI not found. Install Codex, then `codex login` and choose Sign in with ChatGPT."
        )
    name = cfg.codex.server_name
    exe = (
        str(Path(sys.argv[0]).resolve())
        if Path(sys.argv[0]).exists()
        else (shutil.which("astra-agent") or "astra-agent")
    )
    if args.action == "install":
        argv = [codex, "mcp", "add", name, "--", exe]
        if args.config:
            argv += ["--config", str(Path(args.config).resolve())]
        argv.append("mcp")
        print("+", " ".join(argv))
        r = subprocess.run(argv)
        if r.returncode != 0:
            return r.returncode
        _set_codex_approval_mode(name, cfg.codex.approval_mode)
        print(
            f"registered MCP server '{name}' (approval mode: {cfg.codex.approval_mode}). Start `codex` and ask Astra to use it."
        )
        print("For non-interactive runs use: codex exec --approve-for-me ...")
        return 0
    if args.action == "uninstall":
        return subprocess.run([codex, "mcp", "remove", name]).returncode
    return subprocess.run([codex, "mcp", "get", name]).returncode


def _set_codex_approval_mode(name: str, mode: str) -> None:
    """Write default_tools_approval_mode into the server's block in ~/.codex/config.toml."""
    path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    if not path.exists():
        return
    text = path.read_text()
    import re

    header = re.search(
        rf'^\[mcp_servers\.(?:"{re.escape(name)}"|{re.escape(name)})\]\n', text, re.M
    )
    if not header:
        return
    end = text.find("\n[", header.end())
    block = text[header.end() : end if end != -1 else len(text)]
    line = f'default_tools_approval_mode = "{mode}"\n'
    if "default_tools_approval_mode" in block:
        block2 = re.sub(r'default_tools_approval_mode\s*=\s*"[^"]*"\n', line, block)
        text = text[: header.end()] + block2 + (text[end:] if end != -1 else "")
    else:
        text = text[: header.end()] + line + text[header.end() :]
    path.write_text(text)


# ----------------------------------------------------------------------------- testsurface
def cmd_testsurface(args: argparse.Namespace) -> int:
    try:
        from testsurface.server import serve
    except ImportError:
        sys.exit(
            "the synthetic test surface ships with the source tree (testsurface/); run from a checkout"
        )
    server, url = serve(host="127.0.0.1", port=args.port)
    print(url, flush=True)
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()
    return 0


# ----------------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="astra-agent",
        description="Linux computer-use capability layer for GPT-6 Astra via ChatGPT-authenticated Codex (MCP).",
    )
    p.add_argument("--config", help="config.toml path (default: XDG config)")
    p.add_argument("--version", action="version", version=f"astra-linux-agent {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("mcp", help="run the MCP server on stdio (what Codex launches)")
    s.add_argument("--stage", choices=["observe", "headless", "workspace", "desktop"])
    s.add_argument("--monitor")
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=cmd_mcp)

    s = sub.add_parser("doctor", help="check the environment")
    s.set_defaults(fn=cmd_doctor)

    s = sub.add_parser(
        "observe", help="print structured desktop state (and optionally save a screenshot)"
    )
    s.add_argument("--monitor")
    s.add_argument("--out", help="write the screenshot PNG here")
    s.add_argument("--compact", action="store_true")
    s.set_defaults(fn=cmd_observe)

    s = sub.add_parser("stop", help="engage the emergency stop")
    s.add_argument("--reason")
    s.set_defaults(fn=cmd_stop)
    s = sub.add_parser("resume", help="release the emergency stop / takeover")
    s.set_defaults(fn=cmd_resume)

    s = sub.add_parser("headless", help="create/remove the agent's virtual output")
    s.add_argument("action", choices=["create", "remove"])
    s.add_argument("--allow-daemon", action="store_true")
    s.set_defaults(fn=cmd_headless)

    s = sub.add_parser("policy", help="explain how policy classifies an action (dry run)")
    s.add_argument("--typed", help="text typed into a terminal")
    s.add_argument("--shell", help="a shell command")
    s.add_argument("--action", default="fs.write")
    s.add_argument("--lane", default="filesystem")
    s.add_argument("--resource")
    s.add_argument("--app")
    s.add_argument("--title")
    s.set_defaults(fn=cmd_policy)

    s = sub.add_parser("config", help="write an example config")
    s.add_argument("action", choices=["init"])
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_config)

    s = sub.add_parser("codex", help="register/unregister this server with the Codex CLI")
    s.add_argument("action", choices=["install", "uninstall", "status"])
    s.set_defaults(fn=cmd_codex)

    s = sub.add_parser("testsurface", help="serve the synthetic GUI benchmark page")
    s.add_argument("--port", type=int, default=0)
    s.set_defaults(fn=cmd_testsurface)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
