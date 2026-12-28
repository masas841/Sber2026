"""Operator console. The admin bearer never leaves loopback."""
import argparse
import asyncio
import io
import json
from pathlib import Path
import sys

from aiohttp import ClientSession, ClientTimeout, ClientError

from config import number, read_env, token
from control import LIMITS, MAX_IMAGE, MODES, decode, valid_fields, valid_mode


async def execute(args):
    env = read_env(args.env)
    port = number(env, "ADMIN_PORT", 18765)
    url = f"http://127.0.0.1:{port}/admin/{args.op}"
    headers = {"Authorization": "Bearer " + token(env, "ADMIN_TOKEN")}
    payload = {}
    if args.op == "set":
        fields = {k: getattr(args, k) for k in LIMITS if getattr(args, k) is not None}
        if not valid_fields(fields):
            raise ValueError("Задайте scene 1…4 или значения каналов 0…255")
        payload["json"] = fields
    elif args.op == "mode":
        fields = {"mode": args.source, "cooldown": args.cooldown}
        if not valid_mode(fields):
            raise ValueError("Пауза между срабатываниями должна составлять 1000…60000 мс")
        payload["json"] = fields
    elif args.op == "ota":
        manifest = decode(args.manifest.read_text(encoding="utf-8-sig"))
        headers["X-Manifest"] = json.dumps(manifest, separators=(",", ":"), allow_nan=False)
        headers["Content-Type"] = "application/octet-stream"
        if not 0 < args.firmware.stat().st_size <= MAX_IMAGE:
            raise ValueError(f"Допустимый размер OTA 1…{MAX_IMAGE} байт")
        payload["data"] = io.BytesIO(args.firmware.read_bytes())
    elif args.op == "reboot":
        payload["json"] = {}
    timeout = ClientTimeout(total=1800 if args.op == "ota" else 10, sock_connect=3)
    async with ClientSession(timeout=timeout, trust_env=False) as session:
        async with session.request("GET" if args.op == "status" else "POST", url, headers=headers,
                                   allow_redirects=False, **payload) as resp:
            print(await resp.text())
            return 0 if resp.status == 200 else 1


def get_args(argv=None):
    parser = argparse.ArgumentParser(description="Пульт Z102 для одной точки")
    parser.add_argument("--env", type=Path, default=Path(".env"))
    sub = parser.add_subparsers(dest="op", required=True)
    sub.add_parser("status")
    cmd = sub.add_parser("set")
    for key in LIMITS:
        cmd.add_argument("--" + key, type=int)
    mode = sub.add_parser("mode", help="Источник переключения и общая пауза (прошивка v4+)")
    mode.add_argument("--source", required=True, choices=MODES)
    mode.add_argument("--cooldown", required=True, type=int, help="Пауза 1000…60000 мс")
    sub.add_parser("reboot")
    ota = sub.add_parser("ota")
    ota.add_argument("manifest", type=Path)
    ota.add_argument("firmware", type=Path)
    return parser.parse_args(argv)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(execute(get_args())))
    except (OSError, ValueError, ClientError, asyncio.TimeoutError) as exc:
        sys.exit(f"Ошибка пульта: {exc}")
