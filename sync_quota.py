"""Send Codex quota and Token use from this computer to AI Passport."""

import argparse
import asyncio
import datetime as dt
import json
import math
import shutil
import struct
import sys
from contextlib import asynccontextmanager
from token_usage import TOKEN_UNAVAILABLE, TOKEN_WIRE, encode_token_snapshot

DEVICE_NAME = "Passport Codex"
QUOTA_SERVICE = "0da2c2ab-34cb-4581-a597-098def6d0010"
QUOTA_CHAR = "0da2c2ab-34cb-4581-a597-098def6d0011"
REQUEST_CHAR = "0da2c2ab-34cb-4581-a597-098def6d0012"
USAGE_CHAR = "0da2c2ab-34cb-4581-a597-098def6d0013"
WIRE = struct.Struct("<BBBIIIh")
UNAVAILABLE = 255


async def fetch_account(executable, include_usage=False):
    process = await asyncio.create_subprocess_exec(
        executable, "app-server", "--listen", "stdio://",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )

    async def send(method, params=None, request_id=None):
        message = {"method": method}
        if params is not None:
            message["params"] = params
        if request_id is not None:
            message["id"] = request_id
        process.stdin.write((json.dumps(message) + "\n").encode())
        await process.stdin.drain()

    async def response(request_id):
        while line := await process.stdout.readline():
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if message.get("id") == request_id:
                if "error" in message:
                    error = message["error"].get("message", "request failed")
                    raise RuntimeError(f"Codex: {error}")
                return message["result"]
        raise RuntimeError("Codex App Server closed before replying.")

    try:
        async with asyncio.timeout(30):
            await send("initialize", {
                "clientInfo": {"name": "passport_quota", "version": "1.0"},
            }, 1)
            await response(1)
            await send("initialized")
            await send("account/rateLimits/read", request_id=2)
            limits = await response(2)
        usage = None
        if include_usage:
            try:
                async with asyncio.timeout(10):
                    await send("account/usage/read", request_id=3)
                    usage = await response(3)
            except (OSError, RuntimeError, TimeoutError) as error:
                print(f"Account Token history unavailable: {error}", file=sys.stderr, flush=True)
        return limits, usage
    finally:
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
            await process.wait()


async def fetch_limits(executable):
    limits, _ = await fetch_account(executable)
    return limits


def encode_snapshot(result, now):
    bucket = (result.get("rateLimitsByLimitId") or {}).get("codex") or result.get("rateLimits")
    if not bucket or bucket.get("limitId") not in (None, "codex"):
        raise RuntimeError("Codex did not return its standard usage bucket.")
    windows = {}
    for key in ("primary", "secondary"):
        window = bucket.get(key) or {}
        used = window.get("usedPercent")
        if isinstance(used, (int, float)) and not isinstance(used, bool) and math.isfinite(used):
            window_min = window.get("windowDurationMins")
            reset = window.get("resetsAt")
            if not isinstance(reset, int) or not 0 < reset < 2**32:
                reset = 0
            remaining = round(100 - min(100, max(0, used)))
            windows[window_min] = (remaining, reset)
    if not (300 in windows or 10080 in windows):
        raise RuntimeError("Codex did not return a 5-hour or weekly quota window.")
    short, short_reset = windows.get(300, (UNAVAILABLE, 0))
    week, week_reset = windows.get(10080, (UNAVAILABLE, 0))
    utc_offset = int(now.utcoffset().total_seconds() / 60)
    return WIRE.pack(1, short, week, int(now.timestamp()), short_reset, week_reset, utc_offset)


@asynccontextmanager
async def connect_ble(name, address, on_disconnect=None):
    try:
        from bleak import BleakClient, BleakScanner
        from bleak.exc import BleakError
    except ImportError as exc:
        raise RuntimeError("Install the Bluetooth dependency with: python -m pip install bleak") from exc

    def matches(device, advertisement):
        return device.address.casefold() == address.casefold() if address else (
            advertisement.local_name == name or device.name == name or (
                name == DEVICE_NAME and QUOTA_SERVICE in advertisement.service_uuids
            )
        )

    try:
        device = await BleakScanner.find_device_by_filter(matches, timeout=12)
        if not device:
            raise RuntimeError(
                f"Could not find {name}. Turn it on, enable Bluetooth on the PC, "
                "and disconnect any phone app using the Passport."
            )
        async with BleakClient(device, timeout=30, disconnected_callback=on_disconnect,
                               winrt={"use_cached_services": False}) as connection:
            yield connection
    except BleakError as exc:
        raise RuntimeError(f"Bluetooth sync failed: {exc}") from exc


async def write_snapshot(connection, payload):
    await connection.write_gatt_char(QUOTA_CHAR, payload, response=True)
    if await connection.read_gatt_char(QUOTA_CHAR) != payload:
        raise RuntimeError("The Passport returned a different snapshot.")
    short, weekly = (f"{value}%" if value != UNAVAILABLE else "--" for value in payload[1:3])
    print(f"AI Passport confirmed the update. 5 hours: {short} left. Weekly: {weekly} left.", flush=True)


async def sync_once(executable, connection):
    usage_supported = connection.services.get_characteristic(USAGE_CHAR) is not None
    limits, account = await fetch_account(executable, include_usage=usage_supported)
    now = dt.datetime.now().astimezone()
    payload = encode_snapshot(limits, now)
    try:
        if usage_supported:
            usage = await asyncio.to_thread(encode_token_snapshot, account, now)
            await connection.write_gatt_char(USAGE_CHAR, usage, response=True)
            if await connection.read_gatt_char(USAGE_CHAR) != usage:
                raise RuntimeError("The Passport returned different Token counts.")
            _, local_periods, _, _, *counts = TOKEN_WIRE.unpack(usage)
            total, week, today = (f"{value:,}" if value != TOKEN_UNAVAILABLE else "--" for value in counts)
            source = "PC estimates" if local_periods else "account activity"
            print(f"Token usage verified. Account total: {total}; week: {week}; today: {today} ({source}).",
                  flush=True)
    finally:
        await write_snapshot(connection, payload)


async def serve_requests(connection, executable, wake):
    if not connection.services.get_characteristic(REQUEST_CHAR):
        raise RuntimeError("Connected to Passport Codex, but the sync-button firmware is not installed.")

    def request_received(_characteristic, value):
        if value == b"\x01":
            wake.set()

    await connection.start_notify(REQUEST_CHAR, request_received)
    print("Passport Codex connected. Press OK on the device to refresh.", flush=True)
    wake.set()  # Also check for a button press made before the computer connected.
    while connection.is_connected:
        try:
            await asyncio.wait_for(wake.wait(), timeout=20)
        except TimeoutError:
            pass  # Recover a request if a notification was missed.
        wake.clear()
        if not connection.is_connected:
            break
        if await connection.read_gatt_char(REQUEST_CHAR) == b"\x01":
            await sync_once(executable, connection)


async def listen(args):
    while True:
        wake = asyncio.Event()
        try:
            async with connect_ble(args.name, args.address, lambda _client: wake.set()) as connection:
                await serve_requests(connection, args.codex, wake)
            print("Passport Codex disconnected. Reconnecting...", flush=True)
        except (OSError, RuntimeError, TimeoutError) as error:
            print(f"{error} Retrying in 5 seconds.", file=sys.stderr, flush=True)
        await asyncio.sleep(5)


async def main(args):
    if args.listen:
        await listen(args)
        return
    while True:
        try:
            if args.hex:
                result = await fetch_limits(args.codex)
                payload = encode_snapshot(result, dt.datetime.now().astimezone())
                print(payload.hex(" ").upper())
            else:
                async with connect_ble(args.name, args.address) as connection:
                    await sync_once(args.codex, connection)
        except (OSError, RuntimeError, TimeoutError) as error:
            if not args.interval:
                raise
            print(f"{error} Retrying in {args.interval} seconds.", file=sys.stderr, flush=True)
        if not args.interval:
            return
        await asyncio.sleep(args.interval)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", default=shutil.which("codex") or "codex")
    parser.add_argument("--name", default=DEVICE_NAME)
    parser.add_argument("--address", help="Target Bluetooth address when multiple Passports are nearby.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--hex", action="store_true", help="Print only the safe 17-byte payload for a phone BLE app.")
    mode.add_argument("--interval", type=int, metavar="SECONDS", help="Repeat until stopped.")
    mode.add_argument("--listen", action="store_true", help="Listen for OK button presses over Bluetooth.")
    args = parser.parse_args()
    if args.interval is not None and args.interval < 30:
        parser.error("--interval must be at least 30 seconds")
    try:
        asyncio.run(main(args))
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, TimeoutError) as error:
        parser.exit(1, f"{error}\n")
