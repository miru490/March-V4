"""Versioned storage and protocol labels shared by the UI and isolated worker."""
import json
import os
from pathlib import Path
import re

BASE = Path(__file__).resolve().parent
EDITION = "march-open-a1.1"
RUN = (BASE / "RUN.id").read_text(encoding="ascii").strip()

_config = json.loads((BASE / "config.json").read_bytes())
if RUN != EDITION or _config.get("extension") != EDITION:
    raise ValueError("版本标识不一致，请检查 RUN.id 和 config.json")

GPT_MODEL = _config["options"]["model"]
DS_MODEL = _config["deepseek_model"]
if not all(isinstance(x, str) and len(x) <= 128 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:+-]*(?:/[A-Za-z0-9][A-Za-z0-9_.:+-]*)*", x)
           for x in (GPT_MODEL, DS_MODEL)):
    raise ValueError("请检查 config.json 中的模型标识")


def data_home():
    value = os.environ.get("LOCALAPPDATA")
    if not value or not Path(value).is_absolute():
        raise ValueError("找不到 Windows 的本地应用数据目录")
    return Path(value).resolve() / "MarchV4Open"


def live_registry():
    return data_home() / "daily"


def demo_home():
    return data_home() / "demo"


def check_profile(info):
    """Reject profiles from other products, even if opened by an explicit path."""
    mode = info.get("mode")
    authorized = {"synthetic": ("synthetic", "offline"), "live": ("formal", "live")}
    if info.get("release") != RUN or mode not in authorized:
        raise ValueError("仅可使用本版创建的档案")
    if (info.get("identity"), info.get("transport")) != authorized[mode]:
        raise ValueError("档案标识与通道类型不符")
    home = Path(info["registry"]).resolve()
    if (home == live_registry().resolve()) != (mode == "live"):
        raise ValueError("本版的演示档和正式档必须分开登记")
