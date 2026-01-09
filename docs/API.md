# API 文档

Ansnake LED Controller 提供 RESTful API 接口，可通过 HTTP 请求控制灯带。

## 基础信息

- **Base URL**: `http://localhost:8000`
- **Content-Type**: `application/json`

## 端点列表

### 状态查询

#### GET /api/status

获取当前设备状态。

**响应示例：**
```json
{
  "power": true,
  "mode": "mode_solid",
  "params": {"color": [255, 0, 0]},
  "config": {
    "port": "COM3",
    "physical_led_count": 90,
    "protocol_led_count": 180
  }
}
```

---

### 设备配置

#### GET /api/config

获取当前设备配置。

**响应示例：**
```json
{
  "ok": true,
  "config": {
    "port": null,
    "physical_led_count": 90,
    "protocol_led_count": 180
  }
}
```

#### POST /api/config

更新设备配置。会重新初始化控制器。

**请求体：**
```json
{
  "port": "COM3",
  "physical_led_count": 90,
  "protocol_led_count": 180
}
```

**响应示例：**
```json
{
  "ok": true,
  "config": {...},
  "message": "配置已更新，设备已重新初始化"
}
```

---

### 串口列表

#### GET /api/ports

获取系统可用串口列表。

**响应示例：**
```json
{
  "ok": true,
  "ports": [
    {
      "device": "COM3",
      "description": "USB Serial Port",
      "hwid": "USB VID:PID=1234:5678"
    }
  ]
}
```

---

### 显示器列表

#### GET /api/monitors

获取系统显示器列表（用于屏幕追光模式）。

**响应示例：**
```json
{
  "ok": true,
  "monitors": [
    {
      "index": 0,
      "name": "DISPLAY1",
      "width": 1920,
      "height": 1080,
      "x": 0,
      "y": 0,
      "is_primary": true
    }
  ]
}
```

---

### 电源控制

#### POST /api/power

控制设备电源。

**请求体：**
```json
{
  "on": true
}
```

**响应示例：**
```json
{
  "ok": true,
  "power": true
}
```

---

### 模式列表

#### GET /api/modes

获取所有可用灯光模式。

**响应示例：**
```json
{
  "modes": [
    {"name": "mode_solid", "desc": "纯色常亮"},
    {"name": "mode_rainbow", "desc": "彩虹效果"},
    {"name": "mode_screen_ambilight", "desc": "屏幕追光"}
  ]
}
```

#### GET /api/modes/{mode_name}

获取指定模式的参数 schema。

**响应示例：**
```json
{
  "name": "mode_solid",
  "desc": "纯色常亮",
  "params": [
    {
      "name": "color",
      "default": [255, 0, 0],
      "required": false,
      "input_type": "tuple",
      "desc": "RGB 颜色",
      "is_tuple": true,
      "is_color": true,
      "tuple_len": 3
    }
  ]
}
```

---

### 应用模式

#### POST /api/mode/apply

应用灯光模式。

**请求体：**
```json
{
  "mode": "mode_solid",
  "params": {
    "color": [255, 0, 0]
  }
}
```

**响应示例：**
```json
{
  "ok": true,
  "mode": "mode_solid",
  "params": {"color": [255, 0, 0]},
  "power": true
}
```

---

## 屏幕追光参数

`mode_screen_ambilight` 模式支持以下参数：

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `refresh_sec` | float | 0.05 | 刷新间隔（秒） |
| `monitor` | int | 0 | 显示器索引 |
| `span_monitors` | string | "" | 合并多显示器，如 "2,1" |
| `source_monitor` | int | null | 取色来源显示器 |
| `edge_width` | int | 40 | 边缘采样宽度（像素） |
| `sample_size` | int | 12 | 采样尺寸 |
| `brightness` | float | 1.0 | 亮度（0-1） |
| `saturation_boost` | float | 2.0 | 饱和度增强 |
| `smoothing` | float | 0.3 | 平滑系数 |
| `min_change_threshold` | float | 0.03 | 最小变化阈值 |
| `min_saturation` | float | 0.3 | 最小饱和度 |
| `start_corner` | string | "bottom-right" | 起始角 |
| `direction` | string | "ccw" | 方向（cw/ccw） |

**示例请求：**
```json
{
  "mode": "mode_screen_ambilight",
  "params": {
    "monitor": 2,
    "span_monitors": "2,1",
    "source_monitor": 2,
    "start_corner": "bottom-right",
    "direction": "ccw",
    "saturation_boost": 2.0,
    "min_saturation": 0.3
  }
}
```

---

## 错误响应

当请求失败时，响应格式为：

```json
{
  "ok": false,
  "error": "错误信息"
}
```
