import re
import os
import inspect
from typing import Any, Dict, Optional, get_origin, get_args

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import serial.tools.list_ports

from ansnake_controller import AnsnakeController, DeviceConfig

app = FastAPI(title="Ansnake LED Web")

# ---------- 配置（可从环境变量读取） ----------
DEFAULT_PORT = os.environ.get("ANSNAKE_PORT", None)  # None = 自动扫描
DEFAULT_PHYSICAL_LED_COUNT = int(os.environ.get("ANSNAKE_PHYSICAL_LED_COUNT", "90"))
DEFAULT_PROTOCOL_LED_COUNT = int(os.environ.get("ANSNAKE_PROTOCOL_LED_COUNT", "180"))

# ---------- 全局单例 Controller ----------
CONFIG = DeviceConfig(
    port=DEFAULT_PORT,
    physical_led_count=DEFAULT_PHYSICAL_LED_COUNT,
    protocol_led_count=DEFAULT_PROTOCOL_LED_COUNT,
)
CTRL: Optional[AnsnakeController] = None

def get_controller() -> AnsnakeController:
    """获取或初始化 Controller"""
    global CTRL, CONFIG
    if CTRL is None:
        CTRL = AnsnakeController(CONFIG)
    return CTRL

def reinit_controller(new_config: DeviceConfig) -> AnsnakeController:
    """重新初始化 Controller（用于配置变更）"""
    global CTRL, CONFIG
    if CTRL is not None:
        try:
            CTRL.stop_mode()
            CTRL.turn_off()
            CTRL.close()
        except Exception:
            pass
        # 清除单例
        AnsnakeController._instance = None
    CONFIG = new_config
    CTRL = AnsnakeController(CONFIG)
    return CTRL

# 记录当前状态（用于 UI 展示）
STATE: Dict[str, Any] = {
    "power": False,
    "mode": None,
    "params": {},
    "config": {
        "port": DEFAULT_PORT,
        "physical_led_count": DEFAULT_PHYSICAL_LED_COUNT,
        "protocol_led_count": DEFAULT_PROTOCOL_LED_COUNT,
    },
}

def _is_rgb_param(param_name: str, ann_obj, default):
    # 规则：参数名像 color / xxx_color 或标注里出现 RGB
    name = param_name.lower()
    if name == "color" or name.endswith("_color"):
        return True
    s = str(ann_obj) if ann_obj is not None else ""
    if "RGB" in s:
        return True
    # default 若是 3 元 tuple 且数值在 0..255 也视作 RGB
    if isinstance(default, (tuple, list)) and len(default) == 3:
        ok = True
        for x in default:
            if not isinstance(x, (int, float)) or not (0 <= float(x) <= 255):
                ok = False
                break
        if ok:
            return True
    return False

def _tuple_len_from_annotation(ann_obj) -> int | None:
    # 优先用 typing.get_origin/get_args
    try:
        origin = get_origin(ann_obj)
        args = get_args(ann_obj)
        if origin in (tuple, list) and args:
            # Tuple[float, float] -> 2
            # Tuple[int, ...] -> None（可变长）
            if len(args) == 2 and args[1] is Ellipsis:
                return None
            return len(args)
    except Exception:
        pass

    # fallback：从字符串解析 "Tuple[float, float]"
    s = str(ann_obj)
    m = re.search(r"Tuple\[(.+)\]", s)
    if not m:
        return None
    inside = m.group(1)
    if "..." in inside:
        return None
    parts = [p.strip() for p in inside.split(",") if p.strip()]
    return len(parts) if parts else None

def _tuple_elem_kind(default, ann_obj) -> str:
    # 给前端一个提示：number/int/float/text
    # 先看 default
    if isinstance(default, (tuple, list)) and default:
        if all(isinstance(x, int) for x in default):
            return "int"
        if all(isinstance(x, (int, float)) for x in default):
            return "float"
    # 再看 annotation
    s = str(ann_obj)
    if "int" in s:
        return "int"
    if "float" in s:
        return "float"
    return "number"

# ---------- 工具：提取 mode schema ----------
def _short_desc(func) -> str:
    doc = inspect.getdoc(func) or ""
    return doc.splitlines()[0].strip() if doc else ""

def _get_modes() -> Dict[str, Any]:
    out = {}
    ctrl = get_controller()
    for name, fn in inspect.getmembers(ctrl, predicate=callable):
        if not name.startswith("mode_"):
            continue
        out[name] = {
            "name": name,
            "desc": _short_desc(fn),
        }
    # 排序更舒服
    return dict(sorted(out.items(), key=lambda kv: kv[0]))

def parse_args_from_docstring(fn) -> Dict[str, str]:
    doc = inspect.getdoc(fn)
    if not doc:
        return {}

    lines = doc.splitlines()

    # 找到 "Args:" 起点
    start = None
    for i, line in enumerate(lines):
        if line.strip() == "Args:":
            start = i + 1
            break
    if start is None:
        return {}

    arg_desc: Dict[str, str] = {}
    current_key = None

    # param: desc（只允许这种）
    pat = re.compile(r"^\s{4,}(\w+)\s*:\s*(.+)\s*$")

    for line in lines[start:]:
        # Args 段结束：遇到非空且缩进不足 4
        if line.strip() and not line.startswith(" " * 4):
            break

        # 空行：跳过，但不终止（有些人会在 Args 里空行分隔）
        if not line.strip():
            continue

        m = pat.match(line)
        if m:
            current_key = m.group(1)
            arg_desc[current_key] = m.group(2).strip()
            continue

        # 续行：必须已经有 current_key，且缩进更深（>=8）才算续写
        if current_key and line.startswith(" " * 8):
            extra = line.strip()
            if extra:
                arg_desc[current_key] += " " + extra

    return arg_desc

def _mode_schema(mode_name: str) -> Dict[str, Any]:
    ctrl = get_controller()
    if not hasattr(ctrl, mode_name):
        raise KeyError(f"mode not found: {mode_name}")
    fn = getattr(ctrl, mode_name)
    sig = inspect.signature(fn)

    arg_desc_map = parse_args_from_docstring(fn)

    params = []
    for p in sig.parameters.values():
        if p.name == "self":
            continue

        default = None if p.default is inspect._empty else p.default
        ann_obj = None if p.annotation is inspect._empty else p.annotation

        # 默认输入类型
        input_type = "text"
        if isinstance(default, bool):
            input_type = "checkbox"
        elif isinstance(default, (int, float)):
            input_type = "number"

        # 识别 tuple/list
        is_tuple = isinstance(default, (tuple, list)) or ("Tuple" in str(ann_obj)) or ("tuple" in str(ann_obj))
        tuple_len = None
        tuple_elem_kind = None
        is_color = False

        # 检测是否是可变长度 tuple（如 Tuple[int, ...]）
        is_varlen_tuple = False
        if is_tuple:
            # tuple 长度：优先 default，其次 annotation
            if isinstance(default, (tuple, list)) and len(default) > 0:
                tuple_len = len(default)
            else:
                tuple_len = _tuple_len_from_annotation(ann_obj)
            
            # 如果 annotation 里有 "..." 或 tuple_len 为 None/0，视为可变长度
            ann_str = str(ann_obj) if ann_obj else ""
            if "..." in ann_str or tuple_len is None or tuple_len == 0:
                is_varlen_tuple = True
                is_tuple = False  # 关键：不让前端按 tuple 渲染
                input_type = "text"  # 可变长度 tuple 用文本框输入（逗号分隔）
            else:
                input_type = "tuple"  # 固定长度用 tuple 渲染

            # 元素类型提示
            tuple_elem_kind = _tuple_elem_kind(default, ann_obj)

            # RGB / color picker
            is_color = _is_rgb_param(p.name, ann_obj, default)

        params.append({
            "name": p.name,
            "default": default if not is_varlen_tuple else "",  # 可变长度 tuple 默认显示空字符串
            "required": p.default is inspect._empty,
            "input_type": input_type,
            "desc": arg_desc_map.get(p.name, ""),

            "is_tuple": is_tuple,
            "is_varlen_tuple": is_varlen_tuple,
            "tuple_len": tuple_len,
            "tuple_elem_kind": tuple_elem_kind,
            "is_color": is_color,
        })

    return {"name": mode_name, "desc": _short_desc(fn), "params": params}

# ---------- API Models ----------
class PowerReq(BaseModel):
    on: bool

class ApplyReq(BaseModel):
    mode: str
    params: Dict[str, Any] = {}

class ConfigReq(BaseModel):
    port: Optional[str] = None
    physical_led_count: Optional[int] = None
    protocol_led_count: Optional[int] = None

# ---------- 静态页面 ----------
app.mount("/static", StaticFiles(directory="web"), name="static")

@app.get("/", response_class=HTMLResponse)
def index():
    with open("web/index.html", "r", encoding="utf-8") as f:
        return f.read()

# ---------- API ----------
@app.get("/api/status")
def status():
    return STATE

@app.get("/api/modes")
def list_modes():
    return {
        "modes": list(_get_modes().values())
    }

@app.get("/api/modes/{mode_name}")
def get_mode_schema(mode_name: str):
    return _mode_schema(mode_name)

@app.post("/api/power")
def set_power(req: PowerReq):
    ctrl = get_controller()
    if req.on:
        ctrl.turn_on()
    else:
        ctrl.turn_off()
    STATE["power"] = req.on
    return {"ok": True, "power": STATE["power"]}

@app.get("/api/ports")
def list_ports():
    """获取可用串口列表"""
    ports = []
    for port in serial.tools.list_ports.comports():
        ports.append({
            "device": port.device,
            "description": port.description,
            "hwid": port.hwid,
        })
    return {"ok": True, "ports": ports}

@app.get("/api/config")
def get_config():
    """获取当前设备配置"""
    return {
        "ok": True,
        "config": {
            "port": CONFIG.port,
            "physical_led_count": CONFIG.physical_led_count,
            "protocol_led_count": CONFIG.protocol_led_count,
        }
    }

@app.post("/api/config")
def set_config(req: ConfigReq):
    """更新设备配置（需要重新初始化 Controller）"""
    global CONFIG
    try:
        # 构建新配置
        new_port = req.port if req.port is not None else CONFIG.port
        new_physical = req.physical_led_count if req.physical_led_count is not None else CONFIG.physical_led_count
        new_protocol = req.protocol_led_count if req.protocol_led_count is not None else CONFIG.protocol_led_count
        
        # 验证
        if new_physical > new_protocol:
            return {"ok": False, "error": "physical_led_count 不能大于 protocol_led_count"}
        if new_physical <= 0:
            return {"ok": False, "error": "physical_led_count 必须大于 0"}
        
        new_config = DeviceConfig(
            port=new_port if new_port else None,
            physical_led_count=new_physical,
            protocol_led_count=new_protocol,
        )
        
        # 重新初始化
        reinit_controller(new_config)
        
        # 更新状态
        STATE["config"] = {
            "port": new_config.port,
            "physical_led_count": new_config.physical_led_count,
            "protocol_led_count": new_config.protocol_led_count,
        }
        STATE["power"] = False
        STATE["mode"] = None
        STATE["params"] = {}
        
        return {"ok": True, "config": STATE["config"], "message": "配置已更新，设备已重新初始化"}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@app.get("/api/monitors")
def list_monitors():
    """获取所有显示器列表"""
    try:
        from screeninfo import get_monitors
        monitors = get_monitors()
        result = []
        for i, mon in enumerate(monitors):
            result.append({
                "index": i,
                "name": getattr(mon, "name", f"Monitor {i}"),
                "width": mon.width,
                "height": mon.height,
                "x": mon.x,
                "y": mon.y,
                "is_primary": getattr(mon, "is_primary", i == 0),
            })
        return {"ok": True, "monitors": result}
    except ImportError:
        return {"ok": False, "error": "screeninfo 库未安装，请运行: pip install screeninfo"}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@app.post("/api/mode/apply")
def apply_mode(req: ApplyReq):
    try:
        ctrl = get_controller()
        mode = req.mode
        if not hasattr(ctrl, mode):
            return {"ok": False, "error": f"mode not found: {mode}"}

        STATE["power"] = True
        ctrl.turn_on()

        # 1) 停掉旧模式（避免多线程同时写串口）
        ctrl.stop_mode()

        fn = getattr(ctrl, mode)

        # 2) 取 schema（用于决定每个参数怎么转）
        schema = _mode_schema(mode)
        schema_map = {p["name"]: p for p in schema.get("params", [])}

        typed_params: Dict[str, Any] = {}

        def to_bool(x: Any) -> bool:
            if isinstance(x, bool):
                return x
            return str(x).strip().lower() in ("1", "true", "yes", "y", "on")

        def to_number(x: Any):
            # 优先 int（适配 cooling/sparking 等），否则 float
            if isinstance(x, (int, float)):
                return x
            s = str(x).strip()
            try:
                # 纯整数（含负号）
                if s.isdigit() or (s.startswith("-") and s[1:].isdigit()):
                    return int(s)
                return float(s)
            except Exception:
                return x  # 转不了就原样返回

        def to_int255(x: Any) -> int:
            v = to_number(x)
            try:
                v = int(round(float(v)))
            except Exception:
                v = 0
            if v < 0: v = 0
            if v > 255: v = 255
            return v

        def to_tuple_list(x: Any):
            # 前端 tuple 会传 list；如果是字符串，尽量拆 "a,b"
            if isinstance(x, (tuple, list)):
                return list(x)
            if isinstance(x, str) and "," in x:
                return [p.strip() for p in x.split(",")]
            return None

        # 3) 遍历前端传入 params 并转换
        for k, v in (req.params or {}).items():
            if k not in schema_map:
                # 前端多传的字段直接忽略
                continue

            meta = schema_map[k]
            input_type = meta.get("input_type", "text")
            is_tuple = bool(meta.get("is_tuple"))
            is_varlen_tuple = bool(meta.get("is_varlen_tuple"))
            is_color = bool(meta.get("is_color"))
            tuple_elem_kind = meta.get("tuple_elem_kind")  # "int"/"float"/"number"/None

            # --- 可变长度 tuple（如 span_monitors）：从字符串 "2,1" 解析 ---
            if is_varlen_tuple:
                if v is None or (isinstance(v, str) and v.strip() == ""):
                    # 空输入 -> 空 tuple
                    typed_params[k] = ()
                    continue
                # 字符串拆分
                if isinstance(v, str):
                    parts = [p.strip() for p in v.split(",") if p.strip()]
                elif isinstance(v, (list, tuple)):
                    parts = list(v)
                else:
                    parts = [v]
                # 转成 int tuple
                casted = []
                for item in parts:
                    try:
                        casted.append(int(to_number(item)))
                    except Exception:
                        casted.append(item)
                typed_params[k] = tuple(casted)
                continue

            # --- tuple/list 参数（含 RGB color）---
            if is_tuple or input_type == "tuple":
                arr = to_tuple_list(v)
                if arr is None:
                    return {"ok": False, "error": f"param '{k}' expects tuple/list, got: {v!r}"}

                if is_color:
                    # RGB: 强制 3 元 int[0..255]
                    if len(arr) != 3:
                        return {"ok": False, "error": f"param '{k}' (color) expects 3 values, got {len(arr)}"}
                    typed_params[k] = (to_int255(arr[0]), to_int255(arr[1]), to_int255(arr[2]))
                    continue

                # 普通 tuple：按 elem_kind 转
                casted = []
                for item in arr:
                    if tuple_elem_kind == "int":
                        try:
                            casted.append(int(to_number(item)))
                        except Exception:
                            casted.append(item)
                    elif tuple_elem_kind == "float":
                        try:
                            casted.append(float(to_number(item)))
                        except Exception:
                            casted.append(item)
                    else:
                        # number：优先 int 再 float
                        casted.append(to_number(item))

                typed_params[k] = tuple(casted)
                continue

            # --- checkbox ---
            if input_type == "checkbox":
                typed_params[k] = to_bool(v)
                continue

            # --- number ---
            if input_type == "number":
                typed_params[k] = to_number(v)
                continue

            # --- text (string) ---
            typed_params[k] = v

        # 4) 启动新模式
        fn(**typed_params)

        # 5) 更新状态（给 UI 展示）
        STATE["mode"] = mode
        STATE["params"] = typed_params

        return {"ok": True, "mode": mode, "params": typed_params, "power": STATE.get("power", True)}

    except Exception as e:
        # 避免 500，直接返回错误信息给前端
        return {"ok": False, "error": repr(e)}
