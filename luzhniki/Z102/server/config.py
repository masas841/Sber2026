"""Local configuration. No network access and no private signing key."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def read_env(path):
    env = {}
    if path.exists():
        for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, eq, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if not eq or not re.fullmatch(r"[A-Z][A-Z_0-9]*", key) or key in env:
                raise ValueError(f"{path}, строка {number}: ошибка в имени или дубликат")
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            env[key] = value
    env.update(os.environ)
    return env


def token(env, key):
    value = env.get(key, "")
    if not re.fullmatch("[a-fA-F0-9]{64}", value):
        raise ValueError(f"{key}: нужно 64 шестнадцатеричных символа")
    if key in ("DEVICE_TOKEN", "CAMERA_TOKEN") and value.lower() != value:
        raise ValueError(f"{key} должен состоять из цифр и строчных букв a–f")
    return value


def number(env, key, default, low=1, high=65535):
    val = env.get(key, str(default))
    if not val.isdecimal() or not low <= int(val) <= high:
        raise ValueError(f"{key}: ожидается число {low}…{high}")
    return int(val)


def https_url(env, key):
    value = env.get(key, "")
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or not value.isascii() or any(ord(c) < 33 or ord(c) == 127 or c in "\\<>\"'" for c in value)
            or url.port == 0):
        raise ValueError(f"{key}: ожидается полный URL https:// без логина, пробелов и кавычек")
    if key == "PUBLIC_ORIGIN":
        origin = "https://" + url.netloc.lower()
        if value not in (origin, origin + "/") or url.port == 443:
            raise ValueError("PUBLIC_ORIGIN: домен в нижнем регистре без пути и без :443")
        return origin
    return value


@dataclass(frozen=True, repr=False)
class Config:
    origin: str
    sber: str
    device_token: str
    admin_token: str
    public_key: ec.EllipticCurvePublicKey
    port: int
    admin_port: int
    cooldown_ms: int
    cert: Path | None
    key: Path | None
    camera_token: str | None = None
    console_token: str | None = None
    telegram_file: Path | None = None

    @classmethod
    def load(cls, path):
        env = read_env(path)
        device, admin = token(env, "DEVICE_TOKEN"), token(env, "ADMIN_TOKEN")
        camera = token(env, "CAMERA_TOKEN") if "CAMERA_TOKEN" in env else None
        console = token(env,"CONSOLE_TOKEN") if "CONSOLE_TOKEN" in env else None
        if console and console.lower() in (device,admin.lower(),camera):
            raise ValueError("Use an independent console token")
        if device == admin.lower() or camera in (device, admin.lower()):
            raise ValueError("Токены должны быть разными")
        port, admin_port = number(env, "PORT", 18764), number(env, "ADMIN_PORT", 18765)
        if port == admin_port:
            raise ValueError("Порты должны быть разными")
        def file(key):
            return path.parent / env[key] if env.get(key) else None
        cert, key = file("TLS_CERT_FILE"), file("TLS_KEY_FILE")
        if bool(cert) != bool(key):
            raise ValueError("TLS_CERT_FILE и TLS_KEY_FILE нужны вместе")
        pem = file("OTA_PUBLIC_KEY")
        if not pem:
            raise ValueError("Не задан OTA_PUBLIC_KEY")
        pub = serialization.load_pem_public_key(pem.read_bytes())
        if not isinstance(pub, ec.EllipticCurvePublicKey) or not isinstance(pub.curve, ec.SECP256R1):
            raise ValueError("Ожидается публичный PEM ECDSA P-256")
        return cls(https_url(env, "PUBLIC_ORIGIN"), https_url(env, "SBER_URL"), device, admin,
                   pub, port, admin_port, number(env, "COOLDOWN_MS", 3000, 1000, 60000), cert, key,
                   camera,console,file("TELEGRAM_FILE"))
