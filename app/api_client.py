"""UI-side operations. The window never opens a socket or receives saved API keys."""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import api_settings
from release import live_registry


@contextmanager
def _maintenance():
    """Serialize saves against creation, startup and dispatch in another window."""
    from archive05 import exclusive, mutable, readlife
    from march4.store import open_existing

    root = live_registry()
    try:
        root.mkdir(parents=True, exist_ok=True)
        with exclusive(root / "identity.lock"):
            binding = root / "binding.json"
            current = root / "current.json"
            if not binding.exists() and not current.exists():
                yield None
                return
            if not binding.is_file() or not current.is_file():
                raise ValueError("正式档案登记不完整，请先找回原档。")
            folder = Path(json.loads(current.read_bytes())["path"]).resolve()
            if mutable(folder)["mode"] != "live":
                raise ValueError("正式档案不匹配，请先核对登记位置。")
            with exclusive(folder / "start.lock"), exclusive(folder / "service.lock"):
                with closing(open_existing(folder / "working.db", readonly=True)) as db:
                    db.execute("BEGIN")
                    if not readlife(db)["stopped"]:
                        raise ValueError("请先到「运行与维护」安全停止后台，再保存 API 配置。")
                    yield db
    except (OSError, sqlite3.Error, KeyError, TypeError, json.JSONDecodeError):
        raise ValueError("后台正在运行、档案正在使用或配置目录不可用。请先安全停止并核对存储位置。") from None


def _check_route_change(db):
    if db is None:
        return
    if db.execute("""SELECT 1 FROM host_turn WHERE phase IN ('unknown','reserved')
                    UNION ALL SELECT 1 FROM calls05 WHERE stage IN ('held','sent','answered')
                    LIMIT 1""").fetchone():
        raise ValueError("当前还有未结束的请求，请按原服务处理完毕后再切换地址或模型。")


def save(p, *, base, model, key="", clear=False, revision):
    base = api_settings.normalize_base(base)
    model = api_settings.validate_model(model)
    with _maintenance() as db:
        previous = api_settings.snapshot()[p]
        if (base, model) != (previous["base"], previous["model"]):
            _check_route_change(db)
        return api_settings.save(p, base=base, model=model, key=key, clear=clear, revision=revision)


def reset():
    with _maintenance() as db:
        _check_route_change(db)
        return api_settings.reset()


def probe(p, *, base, model, key="", clear=False, revision):
    """Run in a background thread. Send unpersisted input via stdin, never argv."""
    from api_probe import ERRORS

    if p not in ("GPT", "DS"):
        raise ValueError("请选择通道。")
    base = api_settings.normalize_base(base)
    model = api_settings.validate_model(model) if model.strip() else ""
    if key and clear:
        raise ValueError("不能同时清除并填写新密钥。")
    if api_settings.snapshot()["revision"] != revision:
        raise ValueError("另一窗口已更改配置，请重新载入。")
    request = json.dumps(dict(provider=p, base=base, key=key, revision=revision,
                              clear=clear), ensure_ascii=False).encode()
    if len(request) > 32768:
        raise ValueError("输入过长，请检查配置。")
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S", "-X", "utf8",
             str(Path(__file__).with_name("api_probe.py")), "--list"],
            input=request, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=14, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode:
            raise OSError()
        value = json.loads(result.stdout)
        if not isinstance(value, dict):
            raise OSError()
    except subprocess.TimeoutExpired:
        raise ValueError("连接超时，未自动重试。") from None
    except (OSError, ValueError):
        raise ValueError("连接测试进程未能完成，请检查配置。") from None
    if "error" in value:
        raise ValueError(ERRORS.get(value["error"], ERRORS["network"]))
    if api_settings.snapshot()["revision"] != revision:
        raise ValueError("测试期间配置发生变化，请重新载入。")
    models = value.get("models")
    if not isinstance(models, list):
        raise ValueError(ERRORS["format"])
    message = f"已连接，获取到 {len(models)} 个模型。"
    if model and model not in models:
        message += "当前模型未列出，请核对。"
    elif not models:
        message += "可手动输入模型名。"
    return {"models": models, "message": message}
