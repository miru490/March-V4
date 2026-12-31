"""Per-Windows-user API settings. No profile database, network or GUI dependency.

The outer DPAPI record covers endpoints, models and encrypted credentials.
A second DPAPI envelope binds each credential to its provider and exact base.
Reading metadata never decrypts a stored API key.
"""
import base64
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import ipaddress
import json
import os
import re
import time
from urllib.parse import urlsplit
import uuid

from letterguard import sendable
from release import GPT_MODEL, DS_MODEL, data_home


_DEFAULTS = {
    "GPT": ("https://api.openai.com/v1", GPT_MODEL, "MARCH_OPEN_GPT_KEY"),
    "DS": ("https://api.deepseek.com", DS_MODEL, "MARCH_OPEN_DS_KEY"),
}
_NAMESPACE = b"MarchV4Open/api-settings/v1"
_FILENAME = "api-settings.dpapi"
_MAX_BYTES = 64 * 1024
_BAD_FILE = "本机 API 配置损坏或无法解密。请确认 Windows 账号，或备份后重置配置。"
_INVALID_BASE = "请输入有效的 HTTPS 基址，可带端口和路径前缀，不含凭据、查询或片段。"
_SECRET = re.compile(
    r"(?i)(?:^|[/:.])(?:sk-|sk_|gh[pousr]_|github_pat_|AIza[0-9a-z_-]{20,}|"
    r"AKIA[A-Z0-9]{16}|eyJ[A-Za-z0-9_-]{12,}\.|api[_-]?key|bearer[:+_-])"
)


def _provider(p):
    if not isinstance(p, str) or p not in _DEFAULTS:
        raise ValueError("无法识别的服务提供方")
    return _DEFAULTS[p]


def default(p):
    base, model, _ = _provider(p)
    return {"base": base, "model": validate_model(model)}


def normalize_base(value):
    """Canonicalize one HTTPS origin and its optional path prefix, never an operation."""
    if (not isinstance(value, str) or not 1 <= len(value) <= 1024
            or not value.isascii() or not value.isprintable()
            or any(ch in value for ch in " @?#%\\") or _SECRET.search(value)):
        raise ValueError(_INVALID_BASE)
    try:
        u = urlsplit(value)
        host, port = u.hostname, u.port
    except ValueError:
        raise ValueError(_INVALID_BASE) from None
    if u.scheme != "https" or not host or u.netloc.endswith(":") or port == 0:
        raise ValueError(_INVALID_BASE)
    if ":" in host:
        try:
            name = "[" + ipaddress.IPv6Address(host).compressed + "]"
        except ValueError:
            raise ValueError(_INVALID_BASE) from None
        raw_host = "[" + host + "]"
    else:
        labels = host.split(".")
        if len(host) > 253 or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in labels
        ):
            raise ValueError(_INVALID_BASE)
        # Reject ambiguous spellings such as shortened, octal or integer IPv4 forms.
        if all(re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", s) for s in labels):
            try:
                ipaddress.IPv4Address(host)
            except ValueError:
                raise ValueError(_INVALID_BASE) from None
        name = raw_host = host
    if u.netloc.lower() != raw_host + (f":{port}" if port is not None else ""):
        raise ValueError(_INVALID_BASE)
    path = u.path.removesuffix("/")
    if path and any(s in (".", "..") or not re.fullmatch(r"[A-Za-z0-9._~-]+", s)
                    for s in path.split("/")[1:]):
        raise ValueError(_INVALID_BASE)
    if path.lower().endswith(("/responses", "/chat/completions", "/models")):
        raise ValueError("请只填 Base URL，去掉末尾的请求接口名称。")
    return "https://" + name + (f":{port}" if port not in (None, 443) else "") + path


def validate_model(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 128
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:+-]*(?:/[A-Za-z0-9][A-Za-z0-9_.:+-]*)*", value)
            or not sendable(value)
            or _SECRET.search(value)):
        raise ValueError("请输入有效的模型标识，不要填写网址或密钥。")
    return value


def _validate_key(key):
    if not isinstance(key, str) or not re.fullmatch(r"[\x21-\x7e]{1,4096}", key):
        raise ValueError("密钥格式无效，请只填写密钥本身，不含空格、换行或请求头。")
    return key


def _key_request(key, clear):
    if type(clear) is not bool or (clear and key != ""):
        raise ValueError("不能同时输入新密钥和清除已保存的密钥。")
    if key != "":
        _validate_key(key)


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _dpapi(data, entropy, *, decrypt=False):
    """Use CryptProtectData without the machine-wide flag. Never show a system prompt."""
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    ptr = ctypes.POINTER(_Blob)
    call = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    call.argtypes = (ptr, ctypes.c_void_p, ptr, ctypes.c_void_p, ctypes.c_void_p,
                     wintypes.DWORD, ptr)
    call.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel.LocalFree.restype = ctypes.c_void_p
    raw = ctypes.create_string_buffer(data)
    scope = ctypes.create_string_buffer(entropy)
    source = _Blob(len(data), ctypes.addressof(raw))
    label = _Blob(len(entropy), ctypes.addressof(scope))
    result = _Blob()
    try:
        # CRYPTPROTECT_UI_FORBIDDEN
        if not call(ctypes.byref(source), None, ctypes.byref(label), None, None,
                    1, ctypes.byref(result)):
            raise OSError("Windows 数据保护不可用")
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(source.data, 0, source.size)
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            kernel.LocalFree(result.data)


def _label(p, base):
    return _NAMESPACE + b"/key/" + p.encode("ascii") + b"/" + base.encode("ascii")


def _location():
    try:
        return data_home() / _FILENAME
    except (OSError, ValueError, RuntimeError):
        raise ValueError("本机 API 配置目录不可用。") from None


def _revision(data):
    return hashlib.sha256(data).hexdigest()


class _Damaged(ValueError):
    pass


def _load(path):
    try:
        if path.is_symlink():
            raise ValueError("API 配置文件不能是符号链接。")
        with path.open("rb") as stream:
            encrypted = stream.read(_MAX_BYTES + 1)
    except FileNotFoundError:
        profiles = {p: dict(default(p), credential="") for p in _DEFAULTS}
        return _revision(json.dumps(profiles, sort_keys=True).encode()), profiles
    except OSError:
        raise ValueError("无法读取本机 API 配置。") from None
    try:
        if not 0 < len(encrypted) <= _MAX_BYTES:
            raise ValueError()
        profiles = json.loads(_dpapi(encrypted, _NAMESPACE, decrypt=True))
        if not isinstance(profiles, dict) or profiles.keys() != _DEFAULTS.keys():
            raise ValueError()
        for row in profiles.values():
            if not isinstance(row, dict) or set(row) != {"base", "model", "credential"}:
                raise ValueError()
            if normalize_base(row["base"]) != row["base"]:
                raise ValueError()
            validate_model(row["model"])
            base64.b64decode(row["credential"].encode("ascii"), validate=True)
    except (ValueError, OSError, TypeError, AttributeError, RecursionError):
        raise _Damaged(_BAD_FILE) from None
    return _revision(encrypted), profiles


def _has_environment_key(name):
    # The UI only needs the existence of a non-empty value. A size query
    # includes the terminating NUL without retrieving the environment string.
    get = ctypes.WinDLL("kernel32").GetEnvironmentVariableW
    get.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
    get.restype = wintypes.DWORD
    return get(name, None, 0) > 1


def _metadata(revision, profiles):
    result = {"revision": revision}
    for p, row in profiles.items():
        official, _, variable = _provider(p)
        source = "none"
        if row["credential"]:
            source = "saved"
        elif row["base"] == official and _has_environment_key(variable):
            source = "environment"
        result[p] = {"base": row["base"], "model": row["model"], "source": source}
    return result


def snapshot():
    """Return non-secret metadata only. A failed read never falls back to another route."""
    return _metadata(*_load(_location()))


def _current(path, revision):
    actual, profiles = _load(path)
    if actual != revision:
        raise ValueError("API 配置已变化，请刷新后再操作。")
    return profiles


def resolve_key(p, *, base, revision, key="", clear=False):
    """Resolve only the key explicitly authorized for this provider and exact endpoint."""
    official, _, variable = _provider(p)
    base = normalize_base(base)
    _key_request(key, clear)
    row = _current(_location(), revision)[p]
    if key:
        return key
    if not clear and row["credential"]:
        if row["base"] != base:
            raise ValueError("地址已变更，请为新地址输入密钥或清除旧密钥。")
        try:
            data = base64.b64decode(row["credential"], validate=True)
            return _validate_key(_dpapi(data, _label(p, base), decrypt=True).decode("ascii"))
        except (OSError, ValueError):
            raise ValueError("无法解密本机密钥，请重新填写或清除。") from None
    if base == official:
        env_key = os.environ.get(variable)
        if env_key:
            return _validate_key(env_key)
    raise ValueError("缺少可用于此地址的密钥，请先填写。")


@contextmanager
def _write_lock(path):
    """Serialize updates across processes. An interrupted writer releases the OS lock."""
    import msvcrt
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(".lock").open("a+b") as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        raise ValueError("无法写入本机 API 配置，其他窗口可能正在保存，请稍后再试。") from None


def _replace(path, data):
    temp = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".tmp")
    stream = temp.open("xb")
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(5):
            try:
                os.replace(temp, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.02)
    finally:
        temp.unlink(missing_ok=True)


def save(p, *, base, model, key="", clear=False, revision):
    """Replace one route under a whole-file compare-and-swap. Return fresh metadata."""
    _provider(p)
    base, model = normalize_base(base), validate_model(model)
    _key_request(key, clear)
    if key and (key == model or key == base):
        raise ValueError("请检查密钥、地址和模型字段。")
    path = _location()
    with _write_lock(path):
        profiles = _current(path, revision)
        row = profiles[p]
        credential = row["credential"]
        if key:
            try:
                secret = _dpapi(key.encode("ascii"), _label(p, base))
                credential = base64.b64encode(secret).decode("ascii")
            except OSError:
                raise ValueError("无法使用 Windows 数据保护保存密钥。") from None
        elif clear:
            credential = ""
        elif credential and base != row["base"]:
            raise ValueError("地址已变更，请为新地址输入密钥或清除旧密钥。")
        profiles[p] = dict(base=base, model=model, credential=credential)
        try:
            data = _dpapi(json.dumps(profiles, sort_keys=True).encode("ascii"), _NAMESPACE)
        except OSError:
            raise ValueError("无法使用 Windows 数据保护保存配置。") from None
        _replace(path, data)
        return _metadata(_revision(data), profiles)


def reset():
    """Explicit recovery only. Preserve a damaged record and refuse to discard valid data."""
    path = _location()
    with _write_lock(path):
        try:
            _load(path)
        except _Damaged:
            path.rename(path.with_name(f"api-settings.bad-{uuid.uuid4().hex}.dpapi"))
        else:
            raise ValueError("配置正常或尚未建立，未执行重置。")
        return snapshot()
