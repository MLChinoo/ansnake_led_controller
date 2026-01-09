# 屏幕追光使用指南

屏幕追光（Ambilight）功能可以根据屏幕边缘颜色实时控制灯带，营造沉浸式观影/游戏体验。

## 工作原理

1. **边缘采样**：截取屏幕四周边缘区域
2. **颜色提取**：计算每个区域的平均颜色
3. **颜色增强**：提升饱和度，防止颜色变淡
4. **平滑过渡**：使用指数移动平均避免闪烁
5. **LED 映射**：将颜色按灯带物理布局映射到 LED

## 快速开始

### 基础配置

```python
ctrl.mode_screen_ambilight(
    monitor=0,              # 使用主显示器
    brightness=1.0,         # 满亮度
    saturation_boost=2.0,   # 饱和度增强
)
```

### 32:9 超宽屏配置

如果你有两个 16:9 显示器并排，灯带围着 32:9 外框安装：

```python
ctrl.mode_screen_ambilight(
    span_monitors=(2, 1),       # 合并显示器 2 和 1
    source_monitor=2,           # 只从显示器 2 取色
    start_corner="bottom-right",
    direction="ccw",
)
```

## 参数详解

### 显示器相关

| 参数 | 说明 |
|------|------|
| `monitor` | 单显示器时使用的显示器索引 |
| `span_monitors` | 合并多个显示器作为外框（如 "2,1"） |
| `source_monitor` | 取色来源显示器（用于部分屏幕取色） |

### 颜色相关

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `brightness` | 1.0 | 整体亮度（0-1） |
| `saturation_boost` | 2.0 | 饱和度增强系数 |
| `min_saturation` | 0.3 | 最小饱和度，防止颜色变淡 |

### 平滑与性能

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `refresh_sec` | 0.05 | 刷新间隔（秒），即 20 FPS |
| `smoothing` | 0.3 | 平滑系数，越大越平滑 |
| `min_change_threshold` | 0.03 | 最小变化阈值 |
| `edge_width` | 40 | 边缘采样宽度（像素） |
| `sample_size` | 12 | 采样缩放尺寸 |

### 灯带布局

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `start_corner` | "bottom-right" | 灯带起始角 |
| `direction` | "ccw" | 灯带方向（cw=顺时针，ccw=逆时针） |

**起始角选项：**
- `top-left` - 左上角
- `top-right` - 右上角
- `bottom-left` - 左下角
- `bottom-right` - 右下角

## 常见场景配置

### 单显示器

```python
ctrl.mode_screen_ambilight(
    monitor=0,
    start_corner="bottom-right",
    direction="ccw",
)
```

### 双显示器（灯带围着两个屏）

```python
ctrl.mode_screen_ambilight(
    span_monitors=(0, 1),  # 合并显示器 0 和 1
    start_corner="bottom-right",
    direction="ccw",
)
```

### 双显示器（灯带围着两个屏，只从主屏取色）

```python
ctrl.mode_screen_ambilight(
    span_monitors=(0, 1),
    source_monitor=0,  # 只从显示器 0 取色
    start_corner="bottom-right",
    direction="ccw",
)
```

## 性能优化

### CPU 占用过高？

1. **增大 refresh_sec**：如 0.066（15 FPS）
2. **减小 sample_size**：如 8
3. **增大 min_change_threshold**：如 0.05

```python
ctrl.mode_screen_ambilight(
    refresh_sec=0.066,      # 15 FPS
    sample_size=8,
    min_change_threshold=0.05,
)
```

### 颜色响应太慢？

1. **减小 smoothing**：如 0.2
2. **减小 refresh_sec**：如 0.033（30 FPS）

```python
ctrl.mode_screen_ambilight(
    refresh_sec=0.033,  # 30 FPS
    smoothing=0.2,
)
```

### 颜色太淡？

1. **增大 saturation_boost**：如 2.5
2. **增大 min_saturation**：如 0.4

```python
ctrl.mode_screen_ambilight(
    saturation_boost=2.5,
    min_saturation=0.4,
)
```

## 确定灯带布局

如果不确定灯带的起点和方向，可以用测试脚本：

```python
from ansnake_controller import AnsnakeController, DeviceConfig
import time

config = DeviceConfig(physical_led_count=90, protocol_led_count=180)
ctrl = AnsnakeController(config)
ctrl.open()
ctrl.turn_on()

# 测试：让灯带显示红→黄→蓝→绿四段
# 观察哪个角是红色，方向是什么
corners = ["bottom-right", "bottom-left", "top-left", "top-right"]
for corner in corners:
    print(f"测试起点: {corner}")
    ctrl.mode_screen_ambilight(
        monitor=0,
        start_corner=corner,
        direction="ccw",
        saturation_boost=2.0,
    )
    time.sleep(5)

ctrl.turn_off()
ctrl.close()
```

## 故障排除

### 颜色位置不对（旋转了 90°）

调整 `start_corner` 参数。例如从 `bottom-right` 改成 `top-right`。

### 颜色顺序反了

把 `direction` 从 `ccw` 改成 `cw`，或反过来。

### 只有一半灯亮

检查 `physical_led_count` 和 `protocol_led_count` 配置：
- `physical_led_count`：你的实际灯珠数量
- `protocol_led_count`：设备协议要求的数量（通常是 180）

### 设备不响应

1. 检查串口是否正确
2. 检查 `protocol_led_count` 是否为 180（设备固件要求）
