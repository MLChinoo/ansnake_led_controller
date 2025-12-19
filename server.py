import re
import inspect
from typing import Any, Dict, get_origin, get_args

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ansnake_controller import AnsnakeController, DeviceConfig

app = FastAPI(title="Ansnake LED Web")

# ---------- 全局单例 Controller ----------
CONFIG = DeviceConfig(
    port=None,                 # 自动扫描
    physical_led_count=60,     # 启动时指定真实灯珠数
)
CTRL = AnsnakeController(CONFIG)

# 记录当前状态（用于 UI 展示）
STATE: Dict[str, Any] = {
    "power": False,
    "mode": None,
    "params": {},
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
    for name, fn in inspect.getmembers(CTRL, predicate=callable):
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
    if not hasattr(CTRL, mode_name):
        raise KeyError(f"mode not found: {mode_name}")
    fn = getattr(CTRL, mode_name)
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

        if is_tuple:
            # tuple 长度：优先 default，其次 annotation
            if isinstance(default, (tuple, list)):
                tuple_len = len(default)
            else:
                tuple_len = _tuple_len_from_annotation(ann_obj)

            # 元素类型提示
            tuple_elem_kind = _tuple_elem_kind(default, ann_obj)

            # RGB / color picker
            is_color = _is_rgb_param(p.name, ann_obj, default)

            input_type = "tuple"  # 前端按 tuple 渲染

        params.append({
            "name": p.name,
            "default": default,
            "required": p.default is inspect._empty,
            "input_type": input_type,
            "desc": arg_desc_map.get(p.name, ""),

            "is_tuple": is_tuple,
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
    if req.on:
        CTRL.turn_on()
    else:
        CTRL.turn_off()
    STATE["power"] = req.on
    return {"ok": True, "power": STATE["power"]}

@app.post("/api/mode/apply")
def apply_mode(req: ApplyReq):
    try:
        mode = req.mode
        if not hasattr(CTRL, mode):
            return {"ok": False, "error": f"mode not found: {mode}"}

        STATE["power"] = True
        CTRL.turn_on()

        # 1) 停掉旧模式（避免多线程同时写串口）
        CTRL.stop_mode()

        fn = getattr(CTRL, mode)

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
            is_color = bool(meta.get("is_color"))
            tuple_elem_kind = meta.get("tuple_elem_kind")  # "int"/"float"/"number"/None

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
