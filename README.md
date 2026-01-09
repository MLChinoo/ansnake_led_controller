# Ansnake LED Controller

适用于 Ansnake 屏光同步氛围灯的开源控制器，通过逆向工程实现。

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

## ✨ 功能特性

### 灯光效果模式
- **纯色常亮** - 单一颜色恒定显示
- **颜色循环** - 平滑色相变换
- **彩虹频谱** - 流动彩虹效果
- **海浪潮汐** - 模拟海浪起伏
- **电闪雷鸣** - 随机闪电效果
- **呼吸心跳** - 柔和呼吸灯
- **火焰燃烧** - 模拟火焰跳动
- **粒子碰撞** - 粒子物理效果
- **圣诞节日** - 节日氛围灯
- **变幻莫测** - 随机变换
- **浓情夏日** - 暖色调渐变
- **北极冰山** - 冷色调效果

### 🖥️ 屏幕追光（核心功能）
- 根据屏幕边缘颜色实时控制灯带
- **CPU 优化版**：相比官方算法降低 60-80% CPU 占用
- 支持多显示器配置（如 32:9 超宽屏）
- 可调节亮度、饱和度、平滑度
- 智能颜色过渡，避免频繁闪烁

### 🌐 Web 控制界面
- FastAPI 后端 + 响应式 Web 前端
- RESTful API 接口
- 实时设备配置（灯珠数、串口）
- 参数动态调整

## 🚀 快速开始

### 环境要求
- Python 3.10+
- Ansnake LED 设备

### 安装

使用 uv（推荐）：
```bash
uv sync
```

或使用 pip：
```bash
pip install -r requirements.txt
```

### 启动服务器

```bash
# 使用 uv
uv run uvicorn server:app --host 0.0.0.0 --port 8000

# 或使用 python
uvicorn server:app --host 0.0.0.0 --port 8000
```

访问 http://localhost:8000 打开 Web 控制界面。

### 环境变量配置（可选）

```bash
export ANSNAKE_PORT=COM3              # 串口，默认自动扫描
export ANSNAKE_PHYSICAL_LED_COUNT=90  # 物理灯珠数
export ANSNAKE_PROTOCOL_LED_COUNT=180 # 协议灯珠数
```

## 📖 使用指南

### Web 界面

1. **设备配置**：选择串口、设置灯珠数量
2. **模式选择**：从下拉菜单选择灯光效果
3. **参数调整**：根据需要调整各项参数
4. **应用**：点击"应用"按钮生效

### 屏幕追光配置

对于 **32:9 双屏** + **中间 16:9 取色** 的场景：

```
monitor: 2              # 单屏时使用的显示器
span_monitors: 2,1      # 合并显示器 2 和 1 作为外框
source_monitor: 2       # 只从显示器 2 取色
start_corner: bottom-right  # 灯带起点
direction: ccw          # 逆时针方向
saturation_boost: 2.0   # 饱和度增强
min_saturation: 0.3     # 最小饱和度
```

### Python API

```python
from ansnake_controller import AnsnakeController, DeviceConfig

config = DeviceConfig(
    physical_led_count=90,
    protocol_led_count=180,
)
ctrl = AnsnakeController(config)
ctrl.open()
ctrl.turn_on()

# 纯色
ctrl.mode_solid((255, 0, 0))

# 屏幕追光
ctrl.mode_screen_ambilight(
    monitor=2,
    start_corner="bottom-right",
    direction="ccw",
    saturation_boost=2.0,
)
```

## 📚 API 文档

详细 API 文档请查看 [docs/API.md](docs/API.md)

### 常用端点

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/status` | GET | 获取当前状态 |
| `/api/config` | GET/POST | 获取/设置设备配置 |
| `/api/ports` | GET | 获取可用串口列表 |
| `/api/monitors` | GET | 获取显示器列表 |
| `/api/modes` | GET | 获取所有模式列表 |
| `/api/mode/apply` | POST | 应用模式 |
| `/api/power` | POST | 电源控制 |

## 🏗️ 项目结构

```
ansnake_led_controller/
├── ansnake_controller.py   # 核心控制器
├── server.py               # FastAPI 服务器
├── web/
│   └── index.html          # Web 控制界面
├── docs/
│   ├── API.md              # API 文档
│   └── AMBILIGHT.md        # 屏幕追光指南
├── requirements.txt        # 依赖列表
├── pyproject.toml          # 项目配置
├── Dockerfile              # Docker 配置
└── README.md               # 本文件
```

## ⚡ 性能优化

屏幕追光模式针对 CPU 占用进行了深度优化：

- ✅ **边缘采样**：只截取屏幕边缘，不截取整个屏幕
- ✅ **智能缩放**：采样后缩小到小尺寸处理
- ✅ **颜色平滑**：使用指数移动平均避免频繁更新
- ✅ **智能跳帧**：颜色变化小时自动跳过更新
- ✅ **最小饱和度**：防止颜色变淡

典型配置下 CPU 占用仅 **5-15%**（单核）。

## 🤝 贡献

欢迎提交 Issue 和 Pull Request！

## 📄 许可证

本项目基于 MIT 许可证开源，仅供学习和个人使用。

## 🙏 致谢

- 原始逆向工作来自 [MLChinoo/ansnake_led_controller](https://github.com/MLChinoo/ansnake_led_controller)
