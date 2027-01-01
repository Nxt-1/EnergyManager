from __future__ import annotations

import argparse
import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path
from hashlib import sha256

from aiohttp import web

from . import __version__
from .domain import Policy, Snapshot, encode
from .configuration import configured_application, create_configuration_if_missing
from .forecasts import demo_snapshot
from .planner import Planner
from .control import GuardedActuator
from .recovery_web import recovery_web
from .service import Application
from .store import StorageUnavailable, Store
from .web import create_web
from .settings import ConfigurationFile
from .credentials import Credentials


def connection_string(*, addon: bool, demo: bool) -> str:
    name = "demo_postgres_dsn" if demo else "postgres_dsn"
    option = None
    if addon:
        try:
            options = json.loads(Path("/data/options.json").read_text(encoding="utf-8"))
            option = options.get(name)
        except (ValueError, OSError):
            raise StorageUnavailable("Cannot read the add-on connection settings.") from None
    dsn = option if option not in (None, "") else os.environ.get("ENERGYMANAGER_" + name.upper())
    if not isinstance(dsn, str) or not dsn.strip():
        raise StorageUnavailable("The PostgreSQL connection is missing or invalid.")
    return dsn


def inhibit_hardware(directory: Path) -> None:
    # A local flag can only revoke permission. The database remains the source of authority.
    try:
        (directory / "hardware-off").touch(exist_ok=True)
    except OSError:
        print("Cannot save the hardware inhibit. Check data directory access before restarting.", flush=True)


async def listen(app: web.Application, host: str, port: int, switch: asyncio.Event,
                 controller: Application | None = None) -> None:
    runner = web.AppRunner(app, handle_signals=True)
    try:
        await runner.setup()
        await web.TCPSite(runner, host, port).start()
        await switch.wait()
        if controller:
            # Revoke first. The ordinary stop path respects EV hands-off and clears ESS independently.
            controller.shutdown = True
            if controller.hardware:
                controller.hardware.requested = False
                controller.hardware.epoch += 1
            if not controller.demo:
                inhibit_hardware(controller.store.directory)
            if isinstance(controller.actuator, GuardedActuator) and controller.actuator.enabled:
                try:
                    await controller.actuator.stop(controller.revision)
                except (RuntimeError, OSError):
                    print("Hardware disabled. Could not confirm the final stop commands.", flush=True)
    finally:
        await runner.cleanup()


async def serve(host: str, port: int, directory: Path, configuration_path: Path, *, addon: bool,
                demo: bool, policy: Policy, snapshot: Snapshot) -> None:
    loop = asyncio.get_running_loop()
    marker = directory / "hardware-off"
    recovering = marker.exists()
    while True:
        credentials = Credentials(directory.parent if demo else directory, defer_creation=True)
        configuration = ConfigurationFile(configuration_path, addon=addon, mode="demo" if demo else "configured",
                                          credentials=credentials)
        lost = asyncio.Event()

        def disconnected(event: asyncio.Event = lost) -> None:
            loop.call_soon_threadsafe(event.set)

        try:
            if credentials.locked:
                raise StorageUnavailable("Restore the credential key or set up integrations again.")
            dsn = connection_string(addon=addon, demo=demo)
            store = Store(dsn, directory, demo=demo, on_disconnect=disconnected, credentials=credentials)
            try:
                credentials.initialize()
                if recovering and not demo:
                    store.put("hardware_control_enabled", False)
                    try:
                        marker.unlink(missing_ok=True)
                    except OSError:
                        raise StorageUnavailable("Cannot clear hardware inhibit. Check data directory access.") from None
                controller = (Application(store, policy=policy, snapshot=snapshot, demo=True) if demo
                              else configured_application(configuration_path, store, addon=addon))
                app = create_web(controller, configuration=configuration)
                await listen(app, host, port, lost, controller)
                if not lost.is_set():
                    return
                error = "Lost the connection to PostgreSQL."
            finally:
                store.close()
        except (StorageUnavailable, TimeoutError) as exc:
            error = str(exc)
            if not demo:
                inhibit_hardware(directory)
        print(f"Diagnostic mode. {error}", flush=True)
        retry = asyncio.Event()
        await listen(recovery_web(configuration, error, retry), host, port, retry)
        if not retry.is_set():
            return
        recovering = True


def main() -> None:
    parser = argparse.ArgumentParser(description="EnergyManager V6: joint EV/ESS planning and control")
    parser.add_argument("--version", action="version", version=f"EnergyManager {__version__}")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--data", type=Path, default=Path("runtime"), help="Local configuration and export directory")
    parser.add_argument("--fixture", type=Path)
    parser.add_argument(
        "--config", type=Path, help="Configured HA/forecast boundaries; control disabled by default"
    )
    parser.add_argument("--addon", action="store_true")
    parser.add_argument("--ingress", action="store_true")
    parser.add_argument("--budget", type=float, default=120, help="Planning budget for demo and offline solve")
    parser.add_argument(
        "--scenario", choices=("mixed", "winter"), default="mixed", help="Explicit synthetic demo weather"
    )
    parser.add_argument("--solve", type=Path, help="Save one complete offline decision and exit")
    args = parser.parse_args()
    configuration_path: Path | None = args.config
    if args.addon:
        options = json.loads(Path("/data/options.json").read_text(encoding="utf-8"))
        configuration_path = Path(options.get("configuration_file", "/config/energymanager.json"))
        if options.get("mode") == "configured":
            args.config = configuration_path
        elif not args.config:
            args.budget = float(options.get("planning_budget_seconds", 120))
    if not args.config and not 1 <= args.budget <= 600:
        parser.error("Planning budget must be between 1 and 600 seconds")
    if args.config and (args.fixture or args.solve):
        parser.error("Configured service inputs cannot be combined with offline fixture/solve mode")
    if args.fixture and not args.solve:
        parser.error("Frozen fixtures use --solve; use demo or configured inputs for the running service")
    policy = replace(Policy(), planning_budget_seconds=args.budget) if not args.config else Policy()
    snapshot = demo_snapshot(policy=policy, season=args.scenario)
    if args.fixture:
        payload = json.loads(args.fixture.read_text(encoding="utf-8"))
        data = payload.get("snapshot", payload)
        if data is None:
            parser.error("This attempt failed before a replayable snapshot was available")
        expected = payload.get("digest") or payload.get("result", {}).get("input_digest")
        if expected and sha256(encode(data).encode()).hexdigest() != expected:
            parser.error("Frozen decision input checksum mismatch")
        snapshot = Snapshot.from_dict(data)
        snapshot = replace(snapshot, policy=replace(snapshot.policy, planning_budget_seconds=args.budget))
    if args.solve:
        result = Planner().plan(snapshot)
        args.solve.parent.mkdir(parents=True, exist_ok=True)
        args.solve.write_text(encode({"snapshot": snapshot, "result": result}), encoding="utf-8")
        print(
            json.dumps(
                {
                    k: v
                    for k, v in result.items()
                    if k in ("status", "valid", "summary", "seconds", "stages", "reason")
                },
                indent=2,
            )
        )
        raise SystemExit(0 if result.get("valid") else 1)
    configuration_path = configuration_path or args.data / "energymanager.json"
    try:
        created = create_configuration_if_missing(configuration_path)
    except OSError as exc:
        parser.error(f"Cannot create configuration at {configuration_path}: {exc}")
    if created:
        print(
            f"Created starter configuration at {configuration_path}. "
            "Edit it in Settings before using configured inputs. Hardware control is disabled.",
            flush=True,
        )
    directory = args.data if args.config else args.data / "demo"
    directory.mkdir(parents=True, exist_ok=True)
    try:
        asyncio.run(serve("0.0.0.0" if args.ingress else "127.0.0.1", args.port, directory, configuration_path,
                          addon=args.addon, demo=not args.config, policy=policy, snapshot=snapshot))
    except (KeyboardInterrupt, web.GracefulExit):
        pass


if __name__ == "__main__":
    main()
