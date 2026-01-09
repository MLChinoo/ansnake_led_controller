import atexit
import colorsys
import math
import random
import time
import threading
import serial
import serial.tools.list_ports
from dataclasses import dataclass
from typing import Optional, Tuple, List, Dict

RGB = Tuple[int, int, int]


@dataclass(frozen=True)
class DeviceConfig:
    port: Optional[str] = None  # None = 自动扫描
    baudrate: int = 115200
    physical_led_count: int = None
    # 注意：该设备固件要求固定长度帧（常见为 180 颗）。即使实际灯珠更少，也需要按该长度发送。
    protocol_led_count: int = 180
    timeout: float = 0.2
    write_timeout: float = 0.2
    probe_delay_sec: float = 0.02


class AnsnakeController:
    """
    单例串口控制器（自动扫描 COM 端口）
    """
    _instance: Optional["AnsnakeController"] = None
    _instance_lock = threading.Lock()

    def __new__(cls, config: DeviceConfig):
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
        return cls._instance

    def __init__(self, config: DeviceConfig):
        if getattr(self, "_initialized", False):
            return

        if config.physical_led_count > config.protocol_led_count:
            raise ValueError(
                "physical_led_count cannot be greater than protocol_led_count"
            )

        self.config = config
        self._ser: Optional[serial.Serial] = None
        self._io_lock = threading.Lock()

        self._mode_thread: Optional[threading.Thread] = None
        self._mode_stop_event = threading.Event()

        self._power_on: bool = True
        self._power_lock = threading.Lock()

        self._initialized = True

        atexit.register(self.shutdown)

    # ---------- 基础工具 ----------
    @staticmethod
    def _clamp(x: int) -> int:
        return 0 if x < 0 else 255 if x > 255 else x

    # ---------- 串口扫描 & 打开 ----------
    def _is_ansnake_device(self, ser: serial.Serial) -> bool:
        """
        判断当前串口是否为目标设备：
        发送 Ad0，若回包 &0xFE 在 [0x80, 0x8F] 则认为是
        """
        try:
            ser.reset_input_buffer()
            ser.write(b"Ad0")
            ser.flush()
            time.sleep(self.config.probe_delay_sec)
            resp = ser.read(1)
            if not resp:
                return False
            v = resp[0] & 0xFE
            return 0x80 <= v <= 0x8F
        except Exception:
            return False

    def _auto_open_port(self) -> None:
        """
        自动扫描所有串口，找到第一个可响应 Ad0 的设备
        """
        for p in serial.tools.list_ports.comports():
            try:
                ser = serial.Serial(
                    port=p.device,
                    baudrate=self.config.baudrate,
                    bytesize=serial.EIGHTBITS,
                    parity=serial.PARITY_NONE,
                    stopbits=serial.STOPBITS_ONE,
                    timeout=self.config.timeout,
                    write_timeout=self.config.write_timeout,
                )
                if self._is_ansnake_device(ser):
                    self._ser = ser
                    print(f"[Ansnake] Device found on {p.device}")
                    return
                ser.close()
            except Exception:
                continue

        raise RuntimeError("Ansnake LED device not found on any COM port")

    def open(self) -> None:
        if self._ser and self._ser.is_open:
            return

        if self.config.port:
            self._ser = serial.Serial(
                port=self.config.port,
                baudrate=self.config.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=self.config.timeout,
                write_timeout=self.config.write_timeout,
            )
        else:
            self._auto_open_port()

        self._ser.reset_input_buffer()
        self._ser.reset_output_buffer()

    def close(self) -> None:
        self.stop_mode()
        if self._ser and self._ser.is_open:
            self._ser.close()
        self._ser = None

    # ---------- 串口写 ----------
    def _write(self, data: bytes) -> None:
        self.open()
        assert self._ser is not None
        with self._io_lock:
            self._ser.write(data)
            self._ser.flush()

    def _write_checked(self, payload: bytes) -> None:
        with self._power_lock:
            power = self._power_on

        if not power:
            payload = bytes(self.config.protocol_led_count * 3)
        self._write(b"Ada" + payload)

    # ---------- payload 构造 ----------
    def _expand_colors_to_protocol(self, colors: List[RGB]) -> List[RGB]:
        """
        将“物理灯珠长度”的颜色列表扩展到“协议长度”。

        设备侧常见情况：协议长度固定为 180，但实际灯珠可能是 60/90。
        若直接发送 90*3 字节，固件可能不刷新；因此必须发送 180*3。

        扩展策略（尽量兼容）：
        - 若 protocol == physical：直接返回。
        - 若 protocol 是 physical 的整数倍：按整段重复（tile）填满。
          例如 physical=90, protocol=180，则把 90 颗颜色重复 2 次，避免出现“第二段为黑导致覆盖/变暗/不亮”等现象。
        - 否则：前 physical 放颜色，剩余补黑。
        """
        phys = int(self.config.physical_led_count)
        proto = int(self.config.protocol_led_count)

        if phys <= 0:
            return [(0, 0, 0)] * proto

        base = list(colors[:phys])
        if len(base) < phys:
            base.extend([(0, 0, 0)] * (phys - len(base)))

        if proto == phys:
            return base

        if proto % phys == 0:
            times = proto // phys
            return base * times

        # fallback：补黑到协议长度
        out = base[:]
        if len(out) < proto:
            out.extend([(0, 0, 0)] * (proto - len(out)))
        return out[:proto]

    def _colors_to_payload(self, colors: List[RGB]) -> bytes:
        """把颜色列表序列化为协议 payload（长度恒为 protocol_led_count*3）。"""
        expanded = self._expand_colors_to_protocol(colors)
        payload = bytearray()
        for r, g, b in expanded:
            payload.extend([self._clamp(int(r)), self._clamp(int(g)), self._clamp(int(b))])
        assert len(payload) == self.config.protocol_led_count * 3
        return bytes(payload)

    def _build_solid_payload(self, color: RGB) -> bytes:
        r, g, b = (self._clamp(color[0]), self._clamp(color[1]), self._clamp(color[2]))
        colors = [(r, g, b)] * self.config.physical_led_count
        return self._colors_to_payload(colors)

    # ---------- 模式管理 ----------
    def stop_mode(self) -> None:
        self._mode_stop_event.set()
        if self._mode_thread and self._mode_thread.is_alive():
            self._mode_thread.join(timeout=2.0)
        self._mode_thread = None
        self._mode_stop_event.clear()

    def _start_mode_thread(self, target, name: str) -> None:
        self.stop_mode()
        t = threading.Thread(target=target, name=name, daemon=True)
        self._mode_thread = t
        t.start()

    def turn_on(self) -> None:
        with self._power_lock:
            self._power_on = True

    def turn_off(self) -> None:
        with self._power_lock:
            self._power_on = False

        # 立即推一帧黑，避免等待 refresh_sec
        black = bytes(self.config.protocol_led_count * 3)
        self._write(b"Ada" + black)

    def shutdown(self) -> None:
        try:
            self.turn_off()
        finally:
            self.close()

    def mode_solid(self, color: RGB = (255,255,255)) -> None:
        """
        纯色常亮模式：整条灯带保持为同一 RGB 颜色。

        Args:
            color: (R, G, B) 颜色，0~255。
        """
        payload = self._build_solid_payload(color)

        def runner():
            while not self._mode_stop_event.is_set():
                self._write_checked(payload)
                self._mode_stop_event.wait(1.0)

        self._start_mode_thread(runner, "mode_solid")

    def mode_color_loop(self, refresh_sec: float = 0.03, max_channel: int = 220) -> None:
        """
        颜色循环模式：R→G→B 三段渐变轮换（非 HSV，手工通道过渡）。

        Mechanism:
            - 逐帧微调 RGB 通道，实现三基色循环。
            - 每帧发送固长数据帧，保持常亮。

        Args:
            refresh_sec: 帧间隔（秒）。建议 0.02~0.06。
            max_channel: 单通道最大值（<=255），用于限制亮度避免刺眼。建议 160~230。

        Notes:
            - 该模式对“平滑过渡”更敏感：refresh_sec 越小越顺滑。
        """
        state = 0
        r, g, b = 0, 0, 0

        def clamp0n(x: int, n: int) -> int:
            return 0 if x < 0 else (n if x > n else x)

        def next_color() -> RGB:
            nonlocal state, r, g, b
            if state == 0:
                r = clamp0n(r + 1, max_channel)
                if g > 0: g = clamp0n(g - 1, max_channel)
                if b > 0: b = clamp0n(b - 1, max_channel)
                if r == max_channel and g == 0 and b == 0: state += 1
            elif state == 1:
                g = clamp0n(g + 1, max_channel)
                if r > 0: r = clamp0n(r - 1, max_channel)
                if b > 0: b = clamp0n(b - 1, max_channel)
                if r == 0 and g == max_channel and b == 0: state += 1
            elif state == 2:
                b = clamp0n(b + 1, max_channel)
                if g > 0: g = clamp0n(g - 1, max_channel)
                if r > 0: r = clamp0n(r - 1, max_channel)
                if r == 0 and g == 0 and b == max_channel: state += 1
            if state == 3:
                state = 0
            return (r, g, b)

        def runner():
            while not self._mode_stop_event.is_set():
                color = next_color()
                payload = self._build_solid_payload(color)
                self._write_checked(payload)
                self._mode_stop_event.wait(refresh_sec)

        self._start_mode_thread(runner, name="mode_color_loop")

    def mode_color_spectrum(self, refresh_sec: float = 0.05, hue_speed: float = 2.0, brightness: float = 1.0) -> None:
        """
        彩虹/频谱渐变模式：沿灯带空间分布 HSV 色相，并随时间整体滚动。

        Mechanism:
            - 灯带位置 i 映射到 hue = base + i*hue_step。
            - base_hue 每帧增加 hue_speed，使彩虹沿时间流动。

        Args:
            refresh_sec: 帧间隔（秒）。建议 0.03~0.08。
            hue_speed: 每帧色相增量（度）。越大滚动越快，建议 0.5~6.0。
            brightness: HSV 的 V 值（0~1）。建议 0.3~1.0。
        """
        led_n = self.config.physical_led_count
        hue_step = 360.0 / led_n
        base_hue = 0.0

        def hsv_to_rgb_int(h: float, s: float, v: float) -> RGB:
            r, g, b = colorsys.hsv_to_rgb(h / 360.0, s, v)
            return (
                int(r * 255),
                int(g * 255),
                int(b * 255),
            )

        def runner():
            nonlocal base_hue

            while not self._mode_stop_event.is_set():
                rgb_list: List[RGB] = []

                for i in range(led_n):
                    hue = (base_hue + i * hue_step) % 360.0
                    rgb_list.append(hsv_to_rgb_int(hue, 1.0, brightness))

                while len(rgb_list) < self.config.protocol_led_count:
                    rgb_list.append((0, 0, 0))

                payload = bytearray()
                for r, g, b in rgb_list:
                    payload.extend([r, g, b])

                self._write_checked(bytes(payload))

                base_hue = (base_hue + hue_speed) % 360.0
                self._mode_stop_event.wait(refresh_sec)

        self._start_mode_thread(runner, name="mode_color_spectrum")

    def mode_wave_tide(
            self,
            refresh_sec: float = 0.04,
            wave_speed: float = 0.25,
            wave_length: float = 18.0,
            tide_period: float = 6.0,
            base_brightness: float = 0.15,
            wave_brightness: float = 0.85,
            foam_strength: float = 0.35,
    ) -> None:
        """
        海浪潮汐：蓝绿海面波动 + 潮汐整体起伏 + 波峰浪花泛白。

        Mechanism:
            - 主波 + 细波叠加构成水面纹理（sin）。
            - 波峰 crest = wave^2.2 让浪更“尖”。
            - 潮汐 tide_gain 以较慢周期整体抬升/降低亮度。
            - 波峰区域加入白色 foam。

        Args:
            refresh_sec: 帧间隔（秒），建议 0.03~0.06。
            wave_speed: 波前推进速度，建议 0.1~0.6。
            wave_length: 波长（灯珠单位），建议 10~30。
            tide_period: 潮汐周期（秒），建议 4~12。
            base_brightness: 波谷基础亮度（0~1），建议 0.05~0.25。
            wave_brightness: 波峰叠加亮度（0~1），建议 0.4~1.0。
            foam_strength: 浪花白增强（0~1），建议 0.1~0.6。
        """
        led_n = self.config.physical_led_count
        proto_n = self.config.protocol_led_count

        # 小工具：夹紧到 [0,1]
        def clamp01(x: float) -> float:
            return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x

        # 颜色线性插值
        def lerp(a: float, b: float, t: float) -> float:
            return a + (b - a) * t

        def lerp_rgb(c1: RGB, c2: RGB, t: float) -> RGB:
            t = clamp01(t)
            return (
                int(lerp(c1[0], c2[0], t)),
                int(lerp(c1[1], c2[1], t)),
                int(lerp(c1[2], c2[2], t)),
            )

        # 海浪调色板：深海蓝 -> 青蓝 -> 浪花白
        deep = (0, 18, 55)
        teal = (0, 120, 160)
        foam = (230, 245, 255)

        # 给“波峰”一点不规则感：叠加第二个更细的波
        # 用固定相位偏移，不依赖 random，保证可复现
        fine_wave_len = wave_length * 0.45
        fine_wave_speed = wave_speed * 1.8

        def runner():
            start = time.time()
            while not self._mode_stop_event.is_set():
                t = time.time() - start

                # 潮汐：0..1（慢变化）
                # tide_period 越大越慢；在 0.2~1.0 范围内做一个柔和缩放
                tide = 0.5 + 0.5 * math.sin(2 * math.pi * t / max(0.1, tide_period))
                tide_gain = lerp(0.25, 1.0, tide)

                payload = bytearray()

                # 主波相位：让波沿灯带方向流动（phase 随时间增加）
                phase = 2 * math.pi * (t * wave_speed)
                phase2 = 2 * math.pi * (t * fine_wave_speed + 0.37)

                for i in range(led_n):
                    # 位置映射到波的角度：2π * (i / wave_length)
                    x = 2 * math.pi * (i / max(1e-6, wave_length))

                    # 主波 0..1
                    w1 = 0.5 + 0.5 * math.sin(x + phase)

                    # 细波 0..1（让波峰更“碎”、更像水面）
                    x2 = 2 * math.pi * (i / max(1e-6, fine_wave_len))
                    w2 = 0.5 + 0.5 * math.sin(x2 + phase2)

                    # 把 w2 作为扰动（小幅）
                    wave = clamp01(w1 * 0.78 + w2 * 0.22)

                    # 波峰强调：用指数让波峰更尖（更像浪）
                    crest = wave ** 2.2

                    # 亮度（0..1）：基础 + 波峰叠加，再乘潮汐整体增益
                    v = (base_brightness + wave_brightness * crest) * tide_gain
                    v = clamp01(v)

                    # 颜色随 wave 变化：波谷偏 deep，往上偏 teal，波峰带 foam
                    # 先 deep->teal
                    c = lerp_rgb(deep, teal, wave)

                    # 再在接近波峰时叠加浪花白：只在 crest 足够高时增强
                    foam_t = clamp01((crest - 0.65) / 0.35) * foam_strength
                    c2 = lerp_rgb(c, foam, foam_t)

                    # 应用亮度 v（按比例缩放）
                    r = int(c2[0] * v)
                    g = int(c2[1] * v)
                    b = int(c2[2] * v)

                    payload.extend([r, g, b])

                # 后面补黑到协议长度
                if proto_n > led_n:
                    payload.extend([0, 0, 0] * (proto_n - led_n))

                self._write_checked(bytes(payload))
                self._mode_stop_event.wait(refresh_sec)

        self._start_mode_thread(runner, name="mode_wave_tide")

    def mode_lightning_thunder(
            self,
            min_interval: float = 1.5,
            max_interval: float = 4.0,
            strike_flashes: tuple = (2, 4),
            flash_duration: tuple = (0.015, 0.045),
            afterglow_duration: float = 0.8,
            afterglow_color: RGB = (120, 150, 180),
            max_brightness: float = 1.0,
    ) -> None:
        """
        电闪雷鸣：不规则雷击白闪 + 局部撕裂段 + 冷蓝余辉缓慢衰减。

        Mechanism:
            - 随机间隔触发“雷击事件”。
            - 每次事件包含 2~4 次极短白闪（segment 局部点亮）。
            - 闪后进入 afterglow 余辉阶段，亮度指数衰减。

        Args:
            min_interval: 两次雷击最小间隔（秒）。
            max_interval: 两次雷击最大间隔（秒）。
            strike_flashes: 单次雷击闪光次数范围 (min, max)。
            flash_duration: 单次闪光持续时间范围（秒）。
            afterglow_duration: 余辉总时长（秒）。
            afterglow_color: 余辉颜色（冷蓝更像雷后天空）。
            max_brightness: 闪电峰值亮度系数（0~1）。

        Notes:
            - 若你觉得太频繁：增大 min/max_interval。
            - 若你觉得太刺眼：降低 max_brightness 或缩短 flash_duration。
        """
        led_n = self.config.physical_led_count
        proto_n = self.config.protocol_led_count

        def clamp(x: float) -> float:
            return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x

        def build_payload(color: RGB, brightness: float, segment=None) -> bytes:
            """
            segment: None 表示全灯带；
                     (start, end) 表示只点亮一段，制造“撕裂感”
            """
            brightness = clamp(brightness)
            payload = bytearray()

            for i in range(led_n):
                if segment is None or (segment[0] <= i < segment[1]):
                    r = int(color[0] * brightness)
                    g = int(color[1] * brightness)
                    b = int(color[2] * brightness)
                else:
                    r = g = b = 0
                payload.extend([r, g, b])

            if proto_n > led_n:
                payload.extend([0, 0, 0] * (proto_n - led_n))

            return bytes(payload)

        def runner():
            while not self._mode_stop_event.is_set():
                # 等待下一次雷击
                wait_t = random.uniform(min_interval, max_interval)
                if self._mode_stop_event.wait(wait_t):
                    break

                # 决定本次雷击参数
                flashes = random.randint(strike_flashes[0], strike_flashes[1])

                # 随机选择一个“撕裂段”
                seg_len = random.randint(max(3, led_n // 6), max(6, led_n // 2))
                seg_start = random.randint(0, max(0, led_n - seg_len))
                segment = (seg_start, seg_start + seg_len)

                for f in range(flashes):
                    # 闪电主色：冷白偏蓝
                    lightning_color = (
                        random.randint(220, 255),
                        random.randint(230, 255),
                        255,
                    )

                    brightness = random.uniform(0.6, max_brightness)

                    payload = build_payload(lightning_color, brightness, segment)
                    self._write_checked(payload)

                    # 闪光极短
                    if self._mode_stop_event.wait(random.uniform(*flash_duration)):
                        return

                    # 闪光间隙（黑）
                    self._write_checked(build_payload((0, 0, 0), 0.0))
                    if self._mode_stop_event.wait(random.uniform(0.02, 0.06)):
                        return

                # 余辉阶段（冷蓝衰减）
                steps = int(afterglow_duration / 0.05)
                for i in range(steps):
                    if self._mode_stop_event.is_set():
                        return
                    t = 1.0 - (i / steps)  # 从 1 → 0
                    payload = build_payload(afterglow_color, t * 0.5)
                    self._write_checked(payload)
                    self._mode_stop_event.wait(0.05)

                # 完全熄灭
                self._write_checked(build_payload((0, 0, 0), 0.0))

        black = bytes(self.config.protocol_led_count * 3)
        self._write(b"Ada" + black)

        self._start_mode_thread(runner, name="mode_lightning_thunder")

    def mode_breath_heartbeat(
            self,
            color: RGB = (255, 40, 30),
            refresh_sec: float = 0.03,
            breath_period: float = 4.5,
            breath_gamma: float = 2.2,
            heartbeat_bpm: float = 72.0,
            beat_strength: float = 0.55,
            beat_width: float = 0.09,
            double_gap: float = 0.12,
            base_brightness: float = 0.08,
            segment_pulse: bool = True,
    ) -> None:
        """
        呼吸心跳：慢呼吸亮度曲线 + 心跳“咚-咚”双脉冲叠加。

        Mechanism:
            - 呼吸：sin 映射到 0..1，再用 gamma 塑形让变化更柔和。
            - 心跳：每周期 2 个高斯脉冲（强一下 + 弱一下）。
            - 可选中段增强（segment_pulse）让心跳更像“脉搏在中间跳”。

        Args:
            color: 心跳主色，默认暖红。
            refresh_sec: 帧间隔（秒），建议 0.02~0.05。
            breath_period: 呼吸周期（秒），建议 3~7。
            breath_gamma: 呼吸曲线塑形，建议 1.6~3.0（越大越柔）。
            heartbeat_bpm: 心率 BPM，常用 55~110。
            beat_strength: 心跳叠加强度（0~1），建议 0.3~0.8。
            beat_width: 单次跳动脉冲宽度（秒），建议 0.05~0.12。
            double_gap: “咚-咚”两下间隔（秒），建议 0.08~0.18。
            base_brightness: 最暗保留亮度（0~1），建议 0.03~0.15。
            segment_pulse: 是否让中间更强、两端更弱。

        Notes:
            - 若觉得跳动太急：降低 heartbeat_bpm 或增大 beat_width。
            - 若觉得呼吸太快：增大 breath_period。
        """
        led_n = self.config.physical_led_count
        proto_n = self.config.protocol_led_count

        def clamp01(x: float) -> float:
            return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x

        def build_payload(brightness: float, beat_local: float) -> bytes:
            """
            brightness: 全局亮度
            beat_local: 0..1 心跳局部增强（用于 segment_pulse）
            """
            brightness = clamp01(brightness)
            payload = bytearray()

            # 若不做段增强，则 beat_local 恒为 1
            for i in range(led_n):
                local = 1.0
                if segment_pulse:
                    # 中间更强，两端更弱（高斯形）
                    x = (i - (led_n - 1) / 2) / max(1.0, led_n / 6)
                    local = math.exp(-(x * x))  # 0..1

                # 心跳增强只影响一部分亮度，避免把呼吸曲线破坏
                v = clamp01(brightness + beat_strength * beat_local * local)

                r = int(self._clamp(color[0]) * v)
                g = int(self._clamp(color[1]) * v)
                b = int(self._clamp(color[2]) * v)
                payload.extend([r, g, b])

            if proto_n > led_n:
                payload.extend([0, 0, 0] * (proto_n - led_n))

            return bytes(payload)

        def gaussian_pulse(t: float, center: float, width: float) -> float:
            # 高斯脉冲：峰值 1，宽度由 width 控制
            # width 越小越尖
            x = (t - center) / max(1e-6, width)
            return math.exp(-0.5 * x * x)

        def runner():
            start = time.time()

            # 心跳周期
            beat_period = 60.0 / max(1e-6, heartbeat_bpm)

            while not self._mode_stop_event.is_set():
                t = time.time() - start

                # --- 呼吸（0..1） ---
                # sin: [-1,1] -> [0,1]
                breath = 0.5 + 0.5 * math.sin(2 * math.pi * t / max(0.1, breath_period))

                # gamma 塑形，让它更像“慢慢吸气、慢慢呼气”
                breath_shaped = breath ** breath_gamma

                # 呼吸贡献（让它不会全黑）
                breath_component = base_brightness + (1.0 - base_brightness) * breath_shaped * 0.65

                # --- 心跳（0..1） ---
                # 在每个 beat_period 内产生两次脉冲：强一下、弱一下
                phase = t % beat_period
                p1 = gaussian_pulse(phase, center=0.0, width=beat_width)
                p2 = 0.65 * gaussian_pulse(phase, center=double_gap, width=beat_width * 1.1)
                beat = clamp01(p1 + p2)

                # 让心跳随呼吸增强（吸气更明显、呼气更弱）
                beat_local = beat * (0.45 + 0.55 * breath_shaped)

                # 总亮度
                total = clamp01(breath_component + beat_strength * beat_local)

                payload = build_payload(total, beat_local)
                self._write_checked(payload)

                self._mode_stop_event.wait(refresh_sec)

        self._start_mode_thread(runner, name="mode_breath_heartbeat")

    def mode_fire(
            self,
            refresh_sec: float = 0.03,
            cooling: int = 55,
            sparking: int = 130,
            reverse: bool = False,
    ) -> None:
        """
        火焰燃烧：热量扩散上升 + 底部点火 + 火焰色谱映射。

        Mechanism:
            - heat[i] 表示温度（0..255）。
            - 冷却：每帧随机降温。
            - 扩散：热量向上漂移（heat[k] 由下方平均得来）。
            - 点火：在底部区域随机注入高温。
            - 映射：heat -> 黑/红/橙/黄/白。

        Args:
            refresh_sec: 帧间隔（秒），建议 0.02~0.05。
            cooling: 冷却强度，越大火越短更抖；建议 30~90。
            sparking: 点火概率/强度，越大越容易爆亮；建议 80~200。
            reverse: True 则火焰方向反转（从另一端“向上”）。

        Notes:
            - 若火焰太弱：降低 cooling 或提高 sparking。
            - 若火焰太躁：提高 cooling 或降低 sparking。
        """
        led_n = self.config.physical_led_count
        proto_n = self.config.protocol_led_count

        # heat 数组：每颗灯一个温度
        heat: List[int] = [0] * led_n

        def clamp255(x: int) -> int:
            return 0 if x < 0 else 255 if x > 255 else x

        def heat_to_rgb(t: int) -> RGB:
            """
            把 heat(0..255) 映射成火焰颜色
            参考经典 Fire / HeatColor 映射：黑->红->橙->黄->白
            """
            t = clamp255(t)

            # 3 段：0..85, 86..170, 171..255
            if t <= 85:
                # 黑->红
                r = int(t * 3)
                g = 0
                b = 0
            elif t <= 170:
                # 红->橙->黄（加绿）
                t2 = t - 85
                r = 255
                g = int(t2 * 3)
                b = 0
            else:
                # 黄->白（加蓝）
                t3 = t - 170
                r = 255
                g = 255
                b = int(t3 * 3)

            return (clamp255(r), clamp255(g), clamp255(b))

        def build_payload_from_heat() -> bytes:
            payload = bytearray()

            # 生成前 physical_led_count 的 rgb
            for i in range(led_n):
                idx = (led_n - 1 - i) if reverse else i
                r, g, b = heat_to_rgb(heat[idx])
                payload.extend([r, g, b])

            # 后面补黑到 protocol_led_count
            if proto_n > led_n:
                payload.extend([0, 0, 0] * (proto_n - led_n))

            return bytes(payload)

        def runner():
            while not self._mode_stop_event.is_set():
                # 1) 冷却：每个 cell 随机降温
                # cooling 越大，平均降温越多
                for i in range(led_n):
                    cooldown = random.randint(0, ((cooling * 10) // led_n) + 2)
                    heat[i] = clamp255(heat[i] - cooldown)

                # 2) 热量扩散：热量往上漂（从低索引往高索引扩散）
                # 从尾部往前做，避免覆盖
                for k in range(led_n - 1, 1, -1):
                    heat[k] = (heat[k - 1] + heat[k - 2] + heat[k - 2]) // 3

                # 3) 底部火花：随机在底部点燃一些热量（火舌从底部窜出）
                # sparking 越大越容易点燃
                if random.randint(0, 255) < sparking:
                    y = random.randint(0, max(0, min(7, led_n - 1)))  # 底部前 8 颗
                    heat[y] = clamp255(heat[y] + random.randint(160, 255))

                # 4) 输出到灯带
                payload = build_payload_from_heat()
                self._write_checked(payload)

                self._mode_stop_event.wait(refresh_sec)

        self._start_mode_thread(runner, name="mode_fire")

    def mode_particle_collision(
            self,
            refresh_sec: float = 0.03,
            n_particles: int = 4,
            speed_range: Tuple[float, float] = (4.0, 10.0),
            radius_range: Tuple[float, float] = (0.6, 1.2),
            spark_strength: float = 1.2,
            spark_decay: float = 5.5,
            trail: float = 0.15,
            boundary_elastic: float = 1.0,
    ) -> None:
        """
        粒子碰撞：1D 粒子弹性碰撞 + 碰撞火花 + 残影拖尾。

        Mechanism:
            - 粒子在 1D 线段运动，边界反弹。
            - 两两检测重叠则做弹性碰撞（动量/能量守恒）。
            - 碰撞时触发全局白色火花（spark），指数衰减。
            - 可选残影 trail 平滑运动轨迹。

        Args:
            refresh_sec: 帧间隔（秒），建议 0.02~0.05。
            n_particles: 粒子数量，建议 2~8。
            speed_range: 速度范围（LED/秒）。
            radius_range: 粒子“半径”（LED），影响碰撞与渲染范围。
            spark_strength: 火花强度系数，建议 0.6~2.0。
            spark_decay: 火花衰减速度，建议 3~10（越大消失越快）。
            trail: 残影比例（0~0.3），建议 0.08~0.22。
            boundary_elastic: 边界弹性（1.0 完全弹性）。

        Notes:
            - n_particles 太多会更“热闹”，但也更亮更混杂。
            - trail=0 时更“硬核”、运动更清晰。
        """
        led_n = self.config.physical_led_count
        proto_n = self.config.protocol_led_count
        length = float(max(1, led_n - 1))  # 位置范围：0..length

        def clamp01(x: float) -> float:
            return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x

        def clamp255(x: float) -> int:
            if x < 0:
                return 0
            if x > 255:
                return 255
            return int(x)

        def rand_color() -> RGB:
            # 偏“霓虹粒子”更好看：高饱和随机
            palette = [
                (255, 70, 70),
                (70, 255, 160),
                (80, 170, 255),
                (255, 120, 255),
                (255, 220, 80),
            ]
            return random.choice(palette)

        # 粒子数据结构
        particles: List[Dict] = []
        for _ in range(max(1, n_particles)):
            r = random.uniform(*radius_range)
            x = random.uniform(r, length - r)
            v = random.uniform(*speed_range) * random.choice([-1.0, 1.0])
            m = r * r  # 用半径平方当质量（看起来更自然）
            particles.append({
                "x": x,
                "v": v,
                "r": r,
                "m": m,
                "c": rand_color(),
            })

        # 火花（全局叠加白光），用一个随时间衰减的标量
        spark = 0.0
        # 简单残影缓冲（RGB float）
        prev = [(0.0, 0.0, 0.0) for _ in range(led_n)]

        def render() -> bytes:
            nonlocal prev, spark

            # 当前帧缓冲（float）
            buf = [(0.0, 0.0, 0.0) for _ in range(led_n)]

            # 粒子贡献：对附近 LED 做软影响（类似高斯）
            for p in particles:
                x = p["x"]
                r = p["r"]
                cr, cg, cb = p["c"]

                # 影响范围：±(2r) 足够
                lo = max(0, int(math.floor(x - 2.2 * r)))
                hi = min(led_n - 1, int(math.ceil(x + 2.2 * r)))

                for i in range(lo, hi + 1):
                    d = abs(i - x)
                    # 权重：越近越亮；用 smooth bump
                    w = math.exp(-(d * d) / (2 * (0.55 * r) * (0.55 * r)))
                    rr, gg, bb = buf[i]
                    buf[i] = (rr + cr * w, gg + cg * w, bb + cb * w)

            # 火花叠加：白光（全局轻微 + 碰撞瞬间更强）
            if spark > 1e-6:
                s = 255.0 * clamp01(spark)
                for i in range(led_n):
                    rr, gg, bb = buf[i]
                    buf[i] = (rr + s, gg + s, bb + s)

            # 残影：buf = (1-trail)*buf + trail*prev
            if trail > 0:
                t = clamp01(trail)
                new_prev = []
                for i in range(led_n):
                    rr, gg, bb = buf[i]
                    pr, pg, pb = prev[i]
                    rr = (1 - t) * rr + t * pr
                    gg = (1 - t) * gg + t * pg
                    bb = (1 - t) * bb + t * pb
                    new_prev.append((rr, gg, bb))
                    buf[i] = (rr, gg, bb)
                prev = new_prev
            else:
                prev = buf

            # 写出 payload：前 led_n，后补黑到 proto_n
            payload = bytearray()
            for i in range(led_n):
                rr, gg, bb = buf[i]
                payload.extend([clamp255(rr), clamp255(gg), clamp255(bb)])

            if proto_n > led_n:
                payload.extend([0, 0, 0] * (proto_n - led_n))

            return bytes(payload)

        def collide_1d(p1: Dict, p2: Dict) -> bool:
            # 是否相交
            dx = p2["x"] - p1["x"]
            dist = abs(dx)
            min_dist = p1["r"] + p2["r"]
            if dist >= min_dist:
                return False

            # 避免完全重叠导致方向不确定
            if dist < 1e-6:
                dx = random.choice([-1.0, 1.0]) * 1e-3
                dist = abs(dx)

            # 1D 弹性碰撞（动量 + 能量守恒）
            m1, m2 = p1["m"], p2["m"]
            u1, u2 = p1["v"], p2["v"]
            v1 = (u1 * (m1 - m2) + 2 * m2 * u2) / (m1 + m2)
            v2 = (u2 * (m2 - m1) + 2 * m1 * u1) / (m1 + m2)
            p1["v"], p2["v"] = v1, v2

            # 位置分离：把重叠的部分推开
            overlap = (min_dist - dist)
            push = overlap / 2.0
            sign = 1.0 if dx > 0 else -1.0
            p1["x"] -= sign * push
            p2["x"] += sign * push

            # 碰撞触发：火花增强（根据相对速度）
            rel = abs(u1 - u2)
            nonlocal spark
            spark = max(spark, clamp01((rel / 12.0) * spark_strength))
            return True

        def runner():
            nonlocal spark
            last = time.time()

            while not self._mode_stop_event.is_set():
                now = time.time()
                dt = now - last
                last = now
                # dt 防止极端情况
                dt = max(0.001, min(0.08, dt))

                # 1) 更新位置 + 边界碰撞
                for p in particles:
                    p["x"] += p["v"] * dt

                    # 边界反弹
                    if p["x"] < p["r"]:
                        p["x"] = p["r"]
                        p["v"] = -p["v"] * boundary_elastic
                        spark = max(spark, 0.15)
                    elif p["x"] > (length - p["r"]):
                        p["x"] = (length - p["r"])
                        p["v"] = -p["v"] * boundary_elastic
                        spark = max(spark, 0.15)

                # 2) 粒子两两碰撞
                for i in range(len(particles)):
                    for j in range(i + 1, len(particles)):
                        collide_1d(particles[i], particles[j])

                # 3) 火花衰减（指数衰减）
                spark *= math.exp(-spark_decay * dt)

                # 4) 渲染并发送
                payload = render()
                self._write_checked(payload)

                self._mode_stop_event.wait(refresh_sec)

        self._start_mode_thread(runner, name="mode_particle_collision")

    def mode_christmas(
            self,
            refresh_sec: float = 0.04,
            base_brightness: float = 0.35,
            twinkle_rate: float = 0.18,
            twinkle_decay: float = 3.5,
            twinkle_strength: float = 0.85,
            gold_every: int = 7,
            sweep: bool = True,
            sweep_speed: float = 4.0,
    ) -> None:
        """
        圣诞节日：红绿底纹 + 金色点缀 + 雪光闪烁 + 可选扫光。

        Mechanism:
            - 底纹：红绿交替，并按 gold_every 插入金色点。
            - 闪烁：随机产生 twinkle 能量，指数衰减。
            - 扫光：可选金白高亮点沿灯带移动，并带扩散。

        Args:
            refresh_sec: 帧间隔（秒），建议 0.03~0.06。
            base_brightness: 底纹亮度（0~1），建议 0.2~0.5。
            twinkle_rate: 闪烁密度（越大越多），建议 0.08~0.35。
            twinkle_decay: 闪烁衰减速度，建议 2~6。
            twinkle_strength: 闪烁峰值强度，建议 0.5~1.0。
            gold_every: 金色点缀间隔，0 表示不插金。
            sweep: 是否启用扫光。
            sweep_speed: 扫光速度（LED/秒），建议 2~10。

        Notes:
            - 若太亮：降低 base_brightness 或 twinkle_strength。
            - 若太花：增大 gold_every 或降低 twinkle_rate。
        """
        led_n = self.config.physical_led_count
        proto_n = self.config.protocol_led_count

        def clamp01(x: float) -> float:
            return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x

        def lerp(a: float, b: float, t: float) -> float:
            return a + (b - a) * t

        def scale_rgb(c: RGB, s: float) -> RGB:
            s = clamp01(s)
            return (int(c[0] * s), int(c[1] * s), int(c[2] * s))

        def add_rgb(a: RGB, b: RGB) -> RGB:
            return (min(255, a[0] + b[0]), min(255, a[1] + b[1]), min(255, a[2] + b[2]))

        # 圣诞调色板
        RED = (255, 30, 20)
        GREEN = (20, 255, 60)
        GOLD = (255, 190, 60)
        SNOW = (220, 240, 255)  # 冷白/雪光

        # Twinkle 粒子：每颗灯一个闪烁能量（0..1）
        tw = [0.0 for _ in range(led_n)]
        tw_color: List[Optional[RGB]] = [None for _ in range(led_n)]  # 每次闪烁可指定颜色

        sweep_pos = 0.0

        def base_color(i: int) -> RGB:
            # 金色点缀优先
            if gold_every > 0 and (i % gold_every == 0):
                return GOLD
            # 红绿交替
            return RED if (i % 2 == 0) else GREEN

        def runner():
            nonlocal sweep_pos
            last = time.time()

            while not self._mode_stop_event.is_set():
                now = time.time()
                dt = now - last
                last = now
                dt = max(0.001, min(0.08, dt))

                # 1) 产生新的 twinkle（泊松近似）
                # 期望每秒产生 led_n * twinkle_rate 次闪烁
                expected = led_n * twinkle_rate * dt
                # 用概率方式触发多个：循环尝试，简单好用
                # （也可以用 poisson，但这里够了）
                n_try = max(1, int(led_n * dt * 2))
                for _ in range(n_try):
                    if random.random() < expected:
                        idx = random.randrange(led_n)
                        # 若该灯当前已在闪，就跳过或叠加
                        tw[idx] = max(tw[idx], twinkle_strength * random.uniform(0.7, 1.0))
                        # 闪烁颜色：大概率雪白，小概率金色
                        tw_color[idx] = SNOW if random.random() < 0.75 else GOLD

                # 2) 衰减 twinkle
                decay = math.exp(-twinkle_decay * dt)
                for i in range(led_n):
                    tw[i] *= decay
                    if tw[i] < 0.01:
                        tw[i] = 0.0
                        tw_color[i] = None

                # 3) 扫光更新
                if sweep:
                    sweep_pos = (sweep_pos + sweep_speed * dt) % max(1.0, float(led_n))
                sweep_i = int(sweep_pos)

                # 4) 渲染
                payload = bytearray()
                for i in range(led_n):
                    # 底纹
                    c = scale_rgb(base_color(i), base_brightness)

                    # twinkle 叠加（更亮、更偏雪光/金光）
                    if tw[i] > 0.0:
                        tc = tw_color[i] if tw_color[i] is not None else SNOW
                        c = add_rgb(c, scale_rgb(tc, tw[i]))

                    # sweep 叠加：一个移动的金白高亮点（带一点扩散）
                    if sweep:
                        d = min(abs(i - sweep_pos), led_n - abs(i - sweep_pos))  # 环绕距离
                        # 距离越近越亮（高斯/指数）
                        w = math.exp(-(d * d) / 1.8)
                        if w > 0.02:
                            c = add_rgb(c, scale_rgb(GOLD, 0.55 * w))
                            c = add_rgb(c, scale_rgb(SNOW, 0.35 * w))

                    payload.extend([c[0], c[1], c[2]])

                # 后面补黑到协议长度
                if proto_n > led_n:
                    payload.extend([0, 0, 0] * (proto_n - led_n))

                self._write_checked(bytes(payload))
                self._mode_stop_event.wait(refresh_sec)

        self._start_mode_thread(runner, name="mode_christmas")

    def mode_mystery(
            self,
            refresh_sec: float = 0.04,
            scene_duration: Tuple[float, float] = (5.0, 12.0),
            crossfade_sec: float = 1.2,
            brightness: float = 1.0,
            background_black: bool = True,
    ) -> None:
        """
        变幻莫测：多场景随机切换 + 交叉淡入淡出，既不可预测又连续不突兀。

        Scenes:
            - spectrum: 非均匀彩虹流动（空间扭曲 + 呼吸亮度）
            - aurora: 极光帘幕（双高斯带 + 慢摆动）
            - burst: 火花爆发（随机点闪烁衰减）
            - pulse: 波纹脉冲（扩散环状脉冲）

        Args:
            refresh_sec: 帧间隔（秒），建议 0.03~0.06。
            scene_duration: 每个场景持续时间范围（秒）。
            crossfade_sec: 场景切换淡入淡出时长（秒），建议 0.6~2.5。
            brightness: 总亮度缩放（0~1），建议 0.4~1.0。
            background_black: True=黑底更赛博；False=加轻微底光更柔和。

        Notes:
            - 场景越短越“变幻”，crossfade 越短越“跳动”。
            - 若你怕刺眼：brightness 降到 0.6~0.8。
        """
        led_n = self.config.physical_led_count
        proto_n = self.config.protocol_led_count

        def clamp01(x: float) -> float:
            return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x

        def lerp(a: float, b: float, t: float) -> float:
            return a + (b - a) * t

        def lerp_rgb(a: RGB, b: RGB, t: float) -> RGB:
            t = clamp01(t)
            return (int(lerp(a[0], b[0], t)), int(lerp(a[1], b[1], t)), int(lerp(a[2], b[2], t)))

        def add_rgb(a: RGB, b: RGB) -> RGB:
            return (min(255, a[0] + b[0]), min(255, a[1] + b[1]), min(255, a[2] + b[2]))

        def scale_rgb(c: RGB, s: float) -> RGB:
            s = clamp01(s)
            return (int(c[0] * s), int(c[1] * s), int(c[2] * s))

        # 位置 0..1
        pos = [i / max(1, (led_n - 1)) for i in range(led_n)]

        # -------- 场景渲染函数：返回 led_n 个 RGB --------
        def scene_spectrum(t: float) -> List[RGB]:
            base = (t * 35.0) % 360.0
            out = []
            for i in range(led_n):
                # 非均匀色相：加入空间扭曲
                hue = (base + 360.0 * pos[i] + 40.0 * math.sin(2 * math.pi * (pos[i] * 2.0 - t * 0.12))) % 360.0
                # 亮度：慢呼吸 + 小波纹
                v = 0.55 + 0.35 * math.sin(2 * math.pi * (t * 0.10 + pos[i] * 1.2))
                r, g, b = colorsys.hsv_to_rgb(hue / 360.0, 1.0, clamp01(v))
                out.append((int(r * 255), int(g * 255), int(b * 255)))
            return out

        def scene_aurora(t: float) -> List[RGB]:
            green = (30, 255, 140)
            cyan = (30, 210, 255)
            purple = (190, 90, 255)

            # 两条帘幕中心漂移
            mu1 = (0.25 + 0.08 * t) % 1.0
            mu2 = (0.70 - 0.05 * t) % 1.0
            sigma = 0.14

            def gauss(x: float, mu: float) -> float:
                d = abs(x - mu)
                d = min(d, 1.0 - d)
                return math.exp(-(d * d) / (2 * sigma * sigma))

            out = []
            for i in range(led_n):
                x = pos[i]
                w1 = gauss(x, mu1) * (1.0 + 0.18 * math.sin(2 * math.pi * (x * 7.0 - t * 0.7)))
                w2 = gauss(x, mu2) * (1.0 + 0.15 * math.sin(2 * math.pi * (x * 9.0 + t * 0.5)))
                w = clamp01(w1 + w2)

                col1 = lerp_rgb(green, cyan, clamp01(w1))
                col2 = lerp_rgb(cyan, purple, clamp01(w2))
                col = lerp_rgb(col1, col2, 0.5)

                v = 0.15 + 0.85 * w * (0.65 + 0.35 * math.sin(2 * math.pi * t / 8.0))
                out.append(scale_rgb(col, v))
            return out

        # 火花爆发：黑底上随机点闪白/彩
        tw = [0.0] * led_n
        twc = [(255, 255, 255)] * led_n

        def scene_burst(t: float, dt: float) -> List[RGB]:
            # 概率随时间抖动
            rate = 0.25 + 0.25 * (0.5 + 0.5 * math.sin(2 * math.pi * t / 5.0))
            expected = led_n * rate * dt

            for _ in range(max(1, int(led_n * dt * 2))):
                if random.random() < expected:
                    idx = random.randrange(led_n)
                    tw[idx] = max(tw[idx], random.uniform(0.6, 1.0))
                    # 白 or 霓虹彩
                    if random.random() < 0.65:
                        twc[idx] = (230, 245, 255)
                    else:
                        twc[idx] = random.choice([(255, 80, 200), (80, 200, 255), (255, 220, 80)])

            decay = math.exp(-4.0 * dt)
            out = []
            for i in range(led_n):
                tw[i] *= decay
                if tw[i] < 0.01:
                    tw[i] = 0.0
                c = scale_rgb(twc[i], tw[i])
                out.append(c)
            return out

        # 波纹脉冲：几条脉冲从某点扩散
        pulses = []  # each: (center, age)

        def scene_pulse(t: float, dt: float) -> List[RGB]:
            # 偶发产生新脉冲
            if random.random() < 0.15 * dt:
                pulses.append([random.random(), 0.0, random.choice([(80, 170, 255), (255, 100, 220), (100, 255, 180)])])

            # 更新脉冲年龄
            for p in pulses:
                p[1] += dt

            # 移除老脉冲
            pulses[:] = [p for p in pulses if p[1] < 2.8]

            out = [(0, 0, 0) for _ in range(led_n)]
            for i in range(led_n):
                x = pos[i]
                c_acc = (0.0, 0.0, 0.0)
                for center, age, col in pulses:
                    # 波前半径随时间增长
                    r = age * 0.55
                    # 距离波前的偏差
                    d = abs(x - center)
                    d = min(d, 1.0 - d)
                    band = abs(d - r)
                    # 波带宽度
                    w = math.exp(-(band * band) / (2 * 0.02 * 0.02))
                    # 衰减
                    w *= math.exp(-1.2 * age)
                    c_acc = (c_acc[0] + col[0] * w, c_acc[1] + col[1] * w, c_acc[2] + col[2] * w)
                out[i] = (int(min(255, c_acc[0])), int(min(255, c_acc[1])), int(min(255, c_acc[2])))
            return out

        scenes = ["spectrum", "aurora", "burst", "pulse"]

        def render_scene(name: str, t: float, dt: float) -> List[RGB]:
            if name == "spectrum":
                return scene_spectrum(t)
            if name == "aurora":
                return scene_aurora(t)
            if name == "burst":
                return scene_burst(t, dt)
            return scene_pulse(t, dt)

        def runner():
            last = time.time()
            start = last

            current = random.choice(scenes)
            nxt = current
            switch_at = (time.time() - start) + random.uniform(*scene_duration)
            in_xfade = False
            xfade_t = 0.0

            while not self._mode_stop_event.is_set():
                now = time.time()
                dt = max(0.001, min(0.08, now - last))
                last = now
                t = now - start

                # 触发切换
                if t >= switch_at and not in_xfade:
                    nxt = random.choice([s for s in scenes if s != current])
                    in_xfade = True
                    xfade_t = 0.0

                # 渲染
                if in_xfade:
                    xfade_t += dt
                    alpha = clamp01(xfade_t / max(0.05, crossfade_sec))
                    a = render_scene(current, t, dt)
                    b = render_scene(nxt, t, dt)
                    frame = [lerp_rgb(a[i], b[i], alpha) for i in range(led_n)]
                    if alpha >= 1.0:
                        current = nxt
                        in_xfade = False
                        switch_at = t + random.uniform(*scene_duration)
                else:
                    frame = render_scene(current, t, dt)

                # 黑底/底光处理 + 总亮度
                payload = bytearray()
                for i in range(led_n):
                    c = frame[i]
                    if not background_black:
                        # 轻微底光（提升氛围）
                        c = add_rgb(c, (6, 6, 10))
                    c = scale_rgb(c, brightness)
                    payload.extend([c[0], c[1], c[2]])

                if proto_n > led_n:
                    payload.extend([0, 0, 0] * (proto_n - led_n))

                self._write_checked(bytes(payload))
                self._mode_stop_event.wait(refresh_sec)

        self._start_mode_thread(runner, name="mode_mystery")

    def mode_summer(
            self,
            refresh_sec: float = 0.04,
            brightness: float = 1.0,
            heat_wave_strength: float = 0.18,
            drift_speed: float = 0.10,
            bubble_rate: float = 0.20,
            bubble_speed: Tuple[float, float] = (4.0, 9.0),
            bubble_life: Tuple[float, float] = (0.9, 1.8),
            bubble_strength: float = 0.85,
            cool_accent: float = 0.18,
    ) -> None:
        """
        浓情夏日：暖色阳光底 + 热浪扭曲 + 青蓝清凉点缀 + 气泡上浮闪亮。

        Mechanism:
            - 底色：金/橙/粉渐变随时间漂移，并叠加轻微“热浪扭曲”。
            - 清凉点缀：局部混入青蓝，模拟海风/冰饮感。
            - 气泡：白/青亮点从一端移动，带柔边并随寿命衰减。

        Args:
            refresh_sec: 帧间隔（秒），建议 0.03~0.06。
            brightness: 总亮度缩放（0~1），建议 0.4~1.0。
            heat_wave_strength: 热浪扭曲强度（0~0.3）。
            drift_speed: 底色漂移速度，建议 0.05~0.18。
            bubble_rate: 气泡生成密度，建议 0.1~0.4。
            bubble_speed: 气泡速度范围（LED/秒）。
            bubble_life: 气泡寿命范围（秒）。
            bubble_strength: 气泡亮度（0~1）。
            cool_accent: 青蓝点缀比例（0~0.35）。

        Notes:
            - 想更“汽水”：提高 bubble_rate / cool_accent。
            - 想更“夕阳海滩”：降低 cool_accent，提高暖色亮度。
        """
        led_n = self.config.physical_led_count
        proto_n = self.config.protocol_led_count

        def clamp01(x: float) -> float:
            return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x

        def lerp(a: float, b: float, t: float) -> float:
            return a + (b - a) * t

        def lerp_rgb(a: RGB, b: RGB, t: float) -> RGB:
            t = clamp01(t)
            return (int(lerp(a[0], b[0], t)), int(lerp(a[1], b[1], t)), int(lerp(a[2], b[2], t)))

        def add_rgb(a: Tuple[float, float, float], b: Tuple[float, float, float]) -> Tuple[float, float, float]:
            return (a[0] + b[0], a[1] + b[1], a[2] + b[2])

        def scale_rgbf(c: RGB, s: float) -> Tuple[float, float, float]:
            s = clamp01(s)
            return (c[0] * s, c[1] * s, c[2] * s)

        def clamp255(x: float) -> int:
            if x < 0:
                return 0
            if x > 255:
                return 255
            return int(x)

        # 夏日调色板：金橙粉 + 清凉青蓝
        SUN_GOLD = (255, 200, 70)
        SUN_ORANGE = (255, 120, 40)
        SUN_PINK = (255, 80, 120)
        SEA_CYAN = (60, 210, 255)
        FOAM_WHITE = (230, 245, 255)

        # 气泡粒子：{"x": float, "v": float, "t0": float, "life": float, "c": RGB}
        bubbles: List[dict] = []

        # 位置 0..1
        pos = [i / max(1, (led_n - 1)) for i in range(led_n)]

        def spawn_bubble(now_t: float):
            # 从左往右上浮
            x = 0.0
            v = random.uniform(*bubble_speed)
            life = random.uniform(*bubble_life)
            # 颜色：大概率冷白，小概率青蓝
            c = FOAM_WHITE if random.random() < 0.7 else SEA_CYAN
            bubbles.append({"x": x, "v": v, "t0": now_t, "life": life, "c": c})

        def runner():
            last = time.time()
            start = last

            while not self._mode_stop_event.is_set():
                now = time.time()
                dt = max(0.001, min(0.08, now - last))
                last = now
                t = now - start

                # 1) 生成气泡（概率随时间）
                expected = led_n * bubble_rate * dt * 0.08
                # 简单触发
                if random.random() < expected:
                    spawn_bubble(t)
                # 偶尔多来一个，像“气泡串”
                if random.random() < expected * 0.35:
                    spawn_bubble(t)

                # 2) 更新气泡
                new_bubbles = []
                for b in bubbles:
                    age = t - b["t0"]
                    if age <= b["life"]:
                        b["x"] += b["v"] * dt
                        # 超出灯带则自然结束
                        if b["x"] <= (led_n - 1) + 2:
                            new_bubbles.append(b)
                bubbles[:] = new_bubbles

                # 3) 渲染底色（暖色渐变 + 热浪扭曲 + 少量清凉点缀）
                buf = [(0.0, 0.0, 0.0) for _ in range(led_n)]

                for i in range(led_n):
                    x = pos[i]

                    # 热浪扭曲：让渐变位置随时间轻微漂移抖动
                    warp = heat_wave_strength * math.sin(2 * math.pi * (x * 3.0 + t * 0.35)) \
                           + (heat_wave_strength * 0.6) * math.sin(2 * math.pi * (x * 7.0 - t * 0.55))
                    xw = (x + warp + drift_speed * t) % 1.0

                    # 暖色渐变：金 -> 橙 -> 粉（两段）
                    if xw < 0.5:
                        c_warm = lerp_rgb(SUN_GOLD, SUN_ORANGE, xw / 0.5)
                    else:
                        c_warm = lerp_rgb(SUN_ORANGE, SUN_PINK, (xw - 0.5) / 0.5)

                    # 清凉点缀：在部分区域混入青蓝（像海风）
                    cool_mask = 0.5 + 0.5 * math.sin(2 * math.pi * (x * 1.6 - t * 0.12))
                    cool = cool_accent * (cool_mask ** 2.2)
                    c = lerp_rgb(c_warm, SEA_CYAN, cool)

                    # 亮度呼吸（轻微）
                    v = 0.70 + 0.25 * math.sin(2 * math.pi * t / 7.0 + x * 1.4)
                    v = clamp01(v)

                    buf[i] = add_rgb(buf[i], scale_rgbf(c, v))

                # 4) 叠加气泡（白/青亮点，带柔边和衰减）
                for b in bubbles:
                    age = t - b["t0"]
                    life = b["life"]
                    # 气泡亮度：先亮后衰
                    k = 1.0 - (age / max(1e-6, life))
                    k = clamp01(k)
                    k = (k ** 1.6) * bubble_strength

                    cx = b["x"]
                    lo = max(0, int(math.floor(cx - 2)))
                    hi = min(led_n - 1, int(math.ceil(cx + 2)))

                    for i in range(lo, hi + 1):
                        d = abs(i - cx)
                        w = math.exp(-(d * d) / (2 * 0.7 * 0.7))  # 柔边
                        buf[i] = add_rgb(buf[i], scale_rgbf(b["c"], k * w))

                # 5) 写出 payload
                payload = bytearray()
                for i in range(led_n):
                    rr, gg, bb = buf[i]
                    rr = clamp255(rr * clamp01(brightness))
                    gg = clamp255(gg * clamp01(brightness))
                    bb = clamp255(bb * clamp01(brightness))
                    payload.extend([rr, gg, bb])

                if proto_n > led_n:
                    payload.extend([0, 0, 0] * (proto_n - led_n))

                self._write_checked(bytes(payload))
                self._mode_stop_event.wait(refresh_sec)

        self._start_mode_thread(runner, name="mode_summer")

    def mode_arctic_iceberg(
            self,
            refresh_sec: float = 0.04,
            drift_speed: float = 0.03,
            slab_count: int = 3,
            slab_width: Tuple[float, float] = (0.18, 0.35),
            slab_brightness: float = 0.85,
            ambient: float = 0.02,
            highlight_strength: float = 0.35,
            shimmer_strength: float = 0.08,
            crack_rate: float = 0.06,
            crack_length: Tuple[int, int] = (6, 14),
            crack_decay: float = 6.0,
            brightness: float = 1.0,
    ) -> None:
        """
        北极冰山：蓝白冰块缓慢漂移 + 边缘冷白反光 + 偶发冰裂亮纹快速衰减。

        Mechanism:
            - slab: 多个“冰块带”（平顶 + 柔边）在灯带上漂移。
            - highlight: 冰块边缘叠加冷白反光，增强“冰晶感”。
            - crack: 随机触发短裂纹，按指数衰减消失。

        Args:
            refresh_sec: 帧间隔（秒），建议 0.03~0.06。
            drift_speed: 漂移速度，建议 0.01~0.06。
            slab_count: 冰块数量，建议 2~5。
            slab_width: 冰块宽度（占灯带比例），建议 0.12~0.45。
            slab_brightness: 冰块主体亮度（0~1）。
            ambient: 环境底亮（0~0.08），用于维持“冷空气感”。
            highlight_strength: 边缘高光强度（0~0.7）。
            shimmer_strength: 冰面微闪强度（0~0.2），越小越静。
            crack_rate: 裂纹触发率（每秒概率密度），建议 0.02~0.15。
            crack_length: 裂纹长度范围（灯珠数）。
            crack_decay: 裂纹衰减速度，建议 3~10。
            brightness: 总亮度缩放（0~1）。

        Notes:
            - 若想更“静谧冰原”：降低 shimmer_strength 和 crack_rate，增大 drift_speed 的平滑感。
            - 若想更“冰川崩裂”：提高 crack_rate / highlight_strength。
        """
        led_n = self.config.physical_led_count
        proto_n = self.config.protocol_led_count

        # 位置 0..1
        pos = [i / max(1, (led_n - 1)) for i in range(led_n)]

        def clamp01(x: float) -> float:
            return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x

        def lerp(a: float, b: float, t: float) -> float:
            return a + (b - a) * t

        def lerp_rgb(a: RGB, b: RGB, t: float) -> Tuple[float, float, float]:
            t = clamp01(t)
            return (lerp(a[0], b[0], t), lerp(a[1], b[1], t), lerp(a[2], b[2], t))

        def add_rgbf(a, b):
            return (a[0] + b[0], a[1] + b[1], a[2] + b[2])

        def scale_rgbf(c, s: float):
            s = clamp01(s)
            return (c[0] * s, c[1] * s, c[2] * s)

        def clamp255(x: float) -> int:
            if x < 0:
                return 0
            if x > 255:
                return 255
            return int(x)

        # 冰山配色：深冰蓝 -> 淡冰蓝 -> 冷白
        ICE_DEEP = (10, 35, 80)
        ICE_MID = (40, 120, 190)
        ICE_LIGHT = (170, 230, 255)
        ICE_WHITE = (235, 250, 255)

        # 生成 slab 参数（中心、宽度、相对速度、色偏）
        slabs: List[dict] = []
        for _ in range(max(1, slab_count)):
            mu0 = random.random()
            w = random.uniform(*slab_width)  # 占比宽度
            spd = random.uniform(0.6, 1.4) * (1 if random.random() < 0.5 else -1)
            tint = random.uniform(0.0, 1.0)  # 颜色在 mid/light 之间偏移
            slabs.append({"mu0": mu0, "w": w, "spd": spd, "tint": tint})

        # 裂纹状态：None 或 {"start": idx, "len": L, "amp": a}
        crack: Optional[dict] = None
        crack_amp = 0.0

        def circ_dist(x: float, mu: float) -> float:
            d = abs(x - mu)
            return min(d, 1.0 - d)

        def smooth_step(edge0: float, edge1: float, x: float) -> float:
            # 0..1 平滑过渡
            x = clamp01((x - edge0) / max(1e-6, (edge1 - edge0)))
            return x * x * (3 - 2 * x)

        def runner():
            nonlocal crack, crack_amp
            start = time.time()
            last = start

            while not self._mode_stop_event.is_set():
                now = time.time()
                dt = max(0.001, min(0.08, now - last))
                last = now
                t = now - start

                # 1) 随机触发裂纹（事件）
                if crack is None:
                    if random.random() < (crack_rate * dt):
                        L = random.randint(crack_length[0], crack_length[1])
                        s = random.randint(0, max(0, led_n - L))
                        crack = {"start": s, "len": L}
                        crack_amp = 1.0
                else:
                    # 衰减裂纹
                    crack_amp *= math.exp(-crack_decay * dt)
                    if crack_amp < 0.02:
                        crack = None
                        crack_amp = 0.0

                # 2) 渲染
                buf = [(0.0, 0.0, 0.0) for _ in range(led_n)]

                # 冰块层 + 高光层
                for i in range(led_n):
                    x = pos[i]

                    intensity = 0.0  # 冰块覆盖强度（0..N）
                    edge_hint = 0.0  # 边缘感（用来加高光）

                    col_acc = (0.0, 0.0, 0.0)

                    for s in slabs:
                        mu = (s["mu0"] + drift_speed * s["spd"] * t) % 1.0
                        half = s["w"] / 2.0
                        d = circ_dist(x, mu)

                        # 形成“厚重冰块”：中心平、边缘柔
                        # core: d <= half*0.65 基本满强，edge 区域 smooth 下降
                        core = 1.0 - smooth_step(half * 0.65, half, d)
                        core = clamp01(core)

                        # 边缘提示：越接近边缘越强
                        edge = smooth_step(half * 0.55, half, d) * core
                        edge_hint += edge

                        # 颜色：深->中->浅（随 core 强度 + tint）
                        c_mid = lerp_rgb(ICE_DEEP, ICE_MID, 0.55 + 0.35 * s["tint"])
                        c_light = lerp_rgb(ICE_MID, ICE_LIGHT, 0.55 + 0.35 * s["tint"])
                        c = lerp_rgb((int(c_mid[0]), int(c_mid[1]), int(c_mid[2])),
                                     (int(c_light[0]), int(c_light[1]), int(c_light[2])),
                                     core)

                        # 冰面微闪（很轻）
                        shimmer = 1.0 + shimmer_strength * math.sin(2 * math.pi * (x * 6.0 + t * 0.12 + s["tint"]))
                        w = core * shimmer

                        intensity += w
                        col_acc = add_rgbf(col_acc, scale_rgbf(c, w))

                    # 归一化颜色
                    if intensity > 1e-6:
                        col = (col_acc[0] / intensity, col_acc[1] / intensity, col_acc[2] / intensity)
                    else:
                        col = (0.0, 0.0, 0.0)

                    # 亮度：冰块亮度 + 环境底亮
                    v = ambient + slab_brightness * clamp01(intensity)
                    v *= clamp01(brightness)

                    # 边缘高光：叠加冷白（越靠边越明显，但不要过强）
                    hl = clamp01(edge_hint) * highlight_strength

                    rr = col[0] * v + ICE_WHITE[0] * hl
                    gg = col[1] * v + ICE_WHITE[1] * hl
                    bb = col[2] * v + ICE_WHITE[2] * hl

                    buf[i] = (rr, gg, bb)

                # 裂纹层：一段亮白线 + 柔边
                if crack is not None and crack_amp > 0.0:
                    s = crack["start"]
                    L = crack["len"]
                    for i in range(s, min(led_n, s + L)):
                        # 裂纹中心更亮，两端更弱
                        u = (i - s) / max(1, (L - 1))
                        fade = math.sin(math.pi * u)  # 0..1..0
                        w = crack_amp * (0.35 + 0.65 * fade)
                        rr, gg, bb = buf[i]
                        buf[i] = (rr + ICE_WHITE[0] * w, gg + ICE_WHITE[1] * w, bb + ICE_WHITE[2] * w)

                # 3) 输出 payload
                payload = bytearray()
                for i in range(led_n):
                    rr, gg, bb = buf[i]
                    payload.extend([clamp255(rr), clamp255(gg), clamp255(bb)])

                if proto_n > led_n:
                    payload.extend([0, 0, 0] * (proto_n - led_n))

                self._write_checked(bytes(payload))
                self._mode_stop_event.wait(refresh_sec)

        self._start_mode_thread(runner, name="mode_arctic_iceberg")

    def mode_screen_ambilight(
            self,
            refresh_sec: float = 0.005,
            monitor: int = 0,
            span_monitors: Tuple[int, ...] = (),
            source_monitor: int | None = None,
            edge_width: int = 40,
            sample_size: int = 12,
            brightness: float = 1.0,
            saturation_boost: float = 2.0,
            smoothing: float = 0.3,
            min_change_threshold: float = 0.03,
            min_saturation: float = 0.3,
            start_corner: str = "bottom-right",
            direction: str = "ccw",
    ) -> None:
        """
        屏幕追光：根据屏幕边缘颜色实时控制灯带，CPU 优化版。

        Mechanism:
            - 截取屏幕边缘区域并缩小采样。
            - 将屏幕边缘分成与 LED 数量对应的区域。
            - 提取每个区域的平均颜色并映射到 LED。
            - 使用指数移动平均平滑颜色过渡。
            - 颜色变化小于阈值时跳过更新以节省 CPU。

        Args:
            refresh_sec: 帧间隔（秒），建议 0.033~0.066（15~30 FPS）。
            monitor: 监视器编号（0 为主显示器）。
            span_monitors: 将多个显示器合成一个"外框矩形"来追光（例如两台 16:9 并排可视为 32:9）。
                - 为空表示只用 monitor 指定的单个显示器。
                - 例如：(2, 1) 表示把 monitor=2 和 monitor=1 的外接矩形合并后追光。
            source_monitor: 取色来源显示器索引（用于"只在中间16:9播放，但灯条围着32:9外框"的场景）。
                - None 表示取色范围与映射范围一致（默认，推荐）。
                - 若设置为某个 monitor 索引：映射范围仍由 monitor/span_monitors 决定，但取色会从 source_monitor 的边缘按比例映射。
            edge_width: 屏幕边缘采样宽度（像素），建议 30~50。
            sample_size: 每个区域缩放后的采样尺寸（像素），建议 8~16。
            brightness: 总亮度缩放（0~1），建议 0.8~1.0。
            saturation_boost: 饱和度增强系数，建议 1.5~2.5。
            smoothing: 颜色平滑系数（0~1），越大越平滑，建议 0.2~0.5。
            min_change_threshold: 最小变化阈值（0~1），低于此值跳过更新。
            min_saturation: 最小饱和度（0~1），低于此值的颜色会被强制提升饱和度，让颜色更鲜艳。
            start_corner: LED 起始位置，选项: "bottom-left", "bottom-right", "top-right", "top-left"。
            direction: 灯带方向： "cw"(顺时针) 或 "ccw"(逆时针)。你描述的"右下角起点逆时针"可用
                start_corner="bottom-right", direction="ccw"。

        Notes:
            - 若 CPU 占用仍高：增大 refresh_sec 或减小 sample_size。
            - 若颜色跳变太快：增大 smoothing。
            - 若响应太慢：减小 smoothing 或 refresh_sec。
            - 若颜色位置不对：调整 start_corner 参数。
        """
        try:
            import mss
            from PIL import Image
            from screeninfo import get_monitors
        except ImportError as e:
            raise RuntimeError(
                f"屏幕追光功能需要额外依赖: {e}。\n"
                "请安装: pip install mss Pillow screeninfo"
            )

        led_n = self.config.physical_led_count

        def clamp01(x: float) -> float:
            return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x

        def clamp255(x: float) -> int:
            if x < 0:
                return 0
            if x > 255:
                return 255
            return int(x)

        def rgb_to_hsv(r: int, g: int, b: int) -> Tuple[float, float, float]:
            """RGB (0-255) -> HSV (H:0-360, S:0-1, V:0-1)"""
            r, g, b = r / 255.0, g / 255.0, b / 255.0
            mx = max(r, g, b)
            mn = min(r, g, b)
            diff = mx - mn

            if diff == 0:
                h = 0
            elif mx == r:
                h = (60 * ((g - b) / diff) + 360) % 360
            elif mx == g:
                h = (60 * ((b - r) / diff) + 120) % 360
            else:
                h = (60 * ((r - g) / diff) + 240) % 360

            s = 0 if mx == 0 else diff / mx
            v = mx

            return h, s, v

        def hsv_to_rgb(h: float, s: float, v: float) -> Tuple[int, int, int]:
            """HSV (H:0-360, S:0-1, V:0-1) -> RGB (0-255)"""
            c = v * s
            x = c * (1 - abs((h / 60) % 2 - 1))
            m = v - c

            if 0 <= h < 60:
                r, g, b = c, x, 0
            elif 60 <= h < 120:
                r, g, b = x, c, 0
            elif 120 <= h < 180:
                r, g, b = 0, c, x
            elif 180 <= h < 240:
                r, g, b = 0, x, c
            elif 240 <= h < 300:
                r, g, b = x, 0, c
            else:
                r, g, b = c, 0, x

            return (
                clamp255((r + m) * 255),
                clamp255((g + m) * 255),
                clamp255((b + m) * 255),
            )

        def enhance_color(r: int, g: int, b: int) -> Tuple[int, int, int]:
            """增强颜色饱和度，并确保最小饱和度"""
            h, s, v = rgb_to_hsv(r, g, b)
            # 1) 先乘以增强系数
            s = s * saturation_boost
            # 2) 如果饱和度低于阈值且亮度足够，强制提升（避免颜色太淡）
            if s < min_saturation and v > 0.1:
                s = min_saturation
            s = clamp01(s)
            return hsv_to_rgb(h, s, v)

        def color_distance(c1: Tuple[float, float, float], c2: Tuple[float, float, float]) -> float:
            """计算两个颜色的欧氏距离（归一化到 0-1）"""
            dr = (c1[0] - c2[0]) / 255.0
            dg = (c1[1] - c2[1]) / 255.0
            db = (c1[2] - c2[2]) / 255.0
            return math.sqrt(dr * dr + dg * dg + db * db) / math.sqrt(3)

        def runner():
            # 获取监视器信息
            try:
                monitors = get_monitors()
                if span_monitors:
                    idxs = list(span_monitors)
                    valid = [i for i in idxs if isinstance(i, int) and 0 <= i < len(monitors)]
                    if not valid:
                        print(f"[Ambilight] 警告: span_monitors={span_monitors} 无有效索引，回退到 monitor={monitor}")
                        mon = monitors[monitor] if 0 <= monitor < len(monitors) else monitors[0]
                        span_box = None
                    else:
                        # 合并外接矩形
                        left = min(monitors[i].x for i in valid)
                        top = min(monitors[i].y for i in valid)
                        right = max(monitors[i].x + monitors[i].width for i in valid)
                        bottom = max(monitors[i].y + monitors[i].height for i in valid)
                        span_box = {"left": left, "top": top, "width": right - left, "height": bottom - top}
                        mon = None
                else:
                    span_box = None
                    if monitor >= len(monitors):
                        print(f"[Ambilight] 警告: 监视器 {monitor} 不存在，使用主显示器")
                        mon = monitors[0]
                    else:
                        mon = monitors[monitor]
            except Exception as e:
                print(f"[Ambilight] 警告: 无法获取监视器信息: {e}，使用全屏")
                mon = None
                span_box = None

            with mss.mss() as sct:
                # 映射范围（灯条围起来的外框）：map_screen
                if span_box is not None:
                    map_screen = span_box
                elif mon is None:
                    map_screen = sct.monitors[monitor + 1]  # mss 的监视器从 1 开始
                else:
                    map_screen = {"left": mon.x, "top": mon.y, "width": mon.width, "height": mon.height}

                map_w = int(map_screen["width"])
                map_h = int(map_screen["height"])
                map_x = int(map_screen.get("left", 0))
                map_y = int(map_screen.get("top", 0))

                # 取色范围：sample_screen（默认与映射一致；可单独指定 source_monitor）
                sample_screen = map_screen
                if source_monitor is not None:
                    try:
                        if 0 <= int(source_monitor) < len(monitors):
                            sm = monitors[int(source_monitor)]
                            sample_screen = {"left": sm.x, "top": sm.y, "width": sm.width, "height": sm.height}
                        else:
                            print(f"[Ambilight] 警告: source_monitor={source_monitor} 越界，忽略")
                    except Exception as _:
                        print(f"[Ambilight] 警告: source_monitor={source_monitor} 无法解析，忽略")

                samp_w = int(sample_screen["width"])
                samp_h = int(sample_screen["height"])
                samp_x = int(sample_screen.get("left", 0))
                samp_y = int(sample_screen.get("top", 0))

                print(f"[Ambilight] map: {map_w}x{map_h} @ ({map_x},{map_y})")
                if source_monitor is None:
                    print(f"[Ambilight] sample: (same as map)")
                else:
                    print(f"[Ambilight] sample: {samp_w}x{samp_h} @ ({samp_x},{samp_y}) (source_monitor={source_monitor})")
                print(f"[Ambilight] LED: {led_n}, FPS: {1.0/refresh_sec:.1f}")
                print(f"[Ambilight] start_corner: {start_corner}, direction: {direction}")
                if span_monitors:
                    print(f"[Ambilight] span_monitors: {span_monitors}")

                # --- 关键：按周长比例分配 LED（适配 32:9 这种超宽外框） ---
                # 用一个统一的“沿外框周长的参数 s”来为每个 LED 生成采样区域，
                # 这样 top/bottom 会自动分到更多 LED（因为更长），左右侧更少（因为更短）。

                edge_thick_map = int(max(1, min(edge_width, map_w, map_h)))
                edge_thick_samp = int(max(1, min(edge_width, samp_w, samp_h)))

                perimeter = float(2 * (map_w + map_h))
                step = perimeter / float(max(1, led_n))  # 每个 LED 对应的周长步长（像素单位）

                # 每个 start_corner + direction 对应的“遍历边顺序 + 每条边的方向”
                # 方向含义：
                # - top/bottom: "lr"(left->right) / "rl"(right->left)
                # - left/right: "tb"(top->bottom) / "bt"(bottom->top)
                seq_map = {
                    ("top-left", "cw"):    [("top", "lr"), ("right", "tb"), ("bottom", "rl"), ("left", "bt")],
                    ("top-right", "cw"):   [("right", "tb"), ("bottom", "rl"), ("left", "bt"), ("top", "lr")],
                    ("bottom-right", "cw"):[("bottom", "rl"), ("left", "bt"), ("top", "lr"), ("right", "tb")],
                    ("bottom-left", "cw"): [("left", "bt"), ("top", "lr"), ("right", "tb"), ("bottom", "rl")],

                    ("top-left", "ccw"):   [("left", "tb"), ("bottom", "lr"), ("right", "bt"), ("top", "rl")],
                    ("top-right", "ccw"):  [("top", "rl"), ("left", "tb"), ("bottom", "lr"), ("right", "bt")],
                    ("bottom-right", "ccw"):[("right", "bt"), ("top", "rl"), ("left", "tb"), ("bottom", "lr")],
                    ("bottom-left", "ccw"):[("bottom", "lr"), ("right", "bt"), ("top", "rl"), ("left", "tb")],
                }

                dir_norm = str(direction).strip().lower()
                if dir_norm not in ("cw", "ccw"):
                    print(f"[Ambilight] 警告: 未知 direction='{direction}'，使用 ccw")
                    dir_norm = "ccw"

                key = (str(start_corner).strip().lower(), dir_norm)
                if key not in seq_map:
                    print(f"[Ambilight] 警告: 未知 start_corner='{start_corner}'，使用 bottom-right")
                    key = ("bottom-right", dir_norm)

                seq = seq_map[key]

                def seg_len_map(side: str) -> int:
                    return map_w if side in ("top", "bottom") else map_h

                def seg_len_samp(side: str) -> int:
                    return samp_w if side in ("top", "bottom") else samp_h

                def scale_span(rem: float, side: str) -> float:
                    """
                    将映射外框上的 rem（以 map 的边长为单位）按比例映射到 sample 外框的 rem。
                    用于“只在中间16:9取色，但灯条围着32:9外框”的场景。
                    """
                    Lm = float(seg_len_map(side))
                    Ls = float(seg_len_samp(side))
                    if Lm <= 1e-6:
                        return 0.0
                    t = rem / Lm
                    if t < 0:
                        t = 0.0
                    if t > 1:
                        t = 1.0
                    return t * Ls

                # 生成 led_n 个采样区域（最终用于 grab 的是 sample 坐标）
                regions = []
                for i in range(led_n):
                    s = (i + 0.5) * step  # 取中心点
                    # 将 s 映射到 seq 中的某条边
                    rem = s
                    side = seq[0][0]
                    sdir = seq[0][1]
                    for (sd, sd_dir) in seq:
                        L = float(seg_len_map(sd))
                        if rem < L:
                            side, sdir = sd, sd_dir
                            break
                        rem -= L

                    # rem 是该边内的偏移（0..L），先缩放到取色矩形
                    rem_s = scale_span(rem, side)

                    if side in ("top", "bottom"):
                        cx = samp_x + (rem_s if sdir == "lr" else (samp_w - rem_s))
                        w = int(max(1, min(samp_w, step * (samp_w / max(1.0, float(map_w))))))
                        left = int(cx - w / 2)
                        if left < samp_x:
                            left = samp_x
                        if left + w > samp_x + samp_w:
                            left = samp_x + samp_w - w
                        top = samp_y if side == "top" else (samp_y + samp_h - edge_thick_samp)
                        regions.append({"left": left, "top": int(top), "width": int(w), "height": int(edge_thick_samp)})
                    else:
                        cy = samp_y + (rem_s if sdir == "tb" else (samp_h - rem_s))
                        h = int(max(1, min(samp_h, step * (samp_h / max(1.0, float(map_h))))))
                        top = int(cy - h / 2)
                        if top < samp_y:
                            top = samp_y
                        if top + h > samp_y + samp_h:
                            top = samp_y + samp_h - h
                        left = samp_x if side == "left" else (samp_x + samp_w - edge_thick_samp)
                        regions.append({"left": int(left), "top": top, "width": int(edge_thick_samp), "height": int(h)})

                # 初始化颜色缓冲（用于平滑）
                prev_colors = [(0.0, 0.0, 0.0) for _ in range(led_n)]

                while not self._mode_stop_event.is_set():
                    try:
                        colors: List[Tuple[float, float, float]] = []
                        max_color_change = 0.0

                        # 采样每个区域
                        for i, region in enumerate(regions):
                            if i >= led_n:
                                break

                            # 截图并缩小
                            img = sct.grab(region)
                            pil_img = Image.frombytes("RGB", img.size, img.bgra, "raw", "BGRX")
                            pil_img = pil_img.resize((sample_size, sample_size), Image.Resampling.BILINEAR)

                            # 计算平均颜色
                            pixels = list(pil_img.getdata())
                            r_sum = sum(p[0] for p in pixels)
                            g_sum = sum(p[1] for p in pixels)
                            b_sum = sum(p[2] for p in pixels)
                            count = len(pixels)

                            r_avg = r_sum / count
                            g_avg = g_sum / count
                            b_avg = b_sum / count

                            # 增强饱和度
                            r_enh, g_enh, b_enh = enhance_color(int(r_avg), int(g_avg), int(b_avg))

                            # 应用平滑（指数移动平均）
                            alpha = 1.0 - smoothing
                            r_smooth = alpha * r_enh + smoothing * prev_colors[i][0]
                            g_smooth = alpha * g_enh + smoothing * prev_colors[i][1]
                            b_smooth = alpha * b_enh + smoothing * prev_colors[i][2]

                            # 计算颜色变化
                            change = color_distance((r_smooth, g_smooth, b_smooth), prev_colors[i])
                            max_color_change = max(max_color_change, change)

                            prev_colors[i] = (r_smooth, g_smooth, b_smooth)
                            colors.append((r_smooth, g_smooth, b_smooth))

                        # 如果颜色变化太小，跳过本次更新（节省带宽）
                        if max_color_change < min_change_threshold:
                            self._mode_stop_event.wait(refresh_sec)
                            continue

                        # 构建 payload（注意：协议长度可能大于物理灯珠数，例如 180 vs 90）
                        phys_colors: List[RGB] = []
                        for i in range(led_n):
                            if i < len(colors):
                                r, g, b = colors[i]
                                phys_colors.append((
                                    clamp255(r * brightness),
                                    clamp255(g * brightness),
                                    clamp255(b * brightness),
                                ))
                            else:
                                phys_colors.append((0, 0, 0))

                        payload = self._colors_to_payload(phys_colors)
                        self._write_checked(payload)

                    except Exception as e:
                        print(f"[Ambilight] 错误: {e}")

                    self._mode_stop_event.wait(refresh_sec)

        self._start_mode_thread(runner, name="mode_screen_ambilight")