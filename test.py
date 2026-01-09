from ansnake_controller import AnsnakeController, DeviceConfig

cfg = DeviceConfig(
    port=None,
    physical_led_count=90,
    protocol_led_count=180,
)

ctrl = AnsnakeController(cfg)

#ctrl.mode_solid((255, 255, 255))
#ctrl.mode_color_loop(refresh_sec=0.01)
ctrl.mode_color_spectrum(refresh_sec=0.01)
#ctrl.mode_wave_tide()
#ctrl.mode_lightning_thunder()
#ctrl.mode_breath_heartbeat()
#ctrl.mode_fire()
#ctrl.mode_aurora()
#ctrl.mode_particle_collision()
#ctrl.mode_christmas()
#ctrl.mode_mystery()
#ctrl.mode_summer()
#ctrl.mode_arctic_iceberg()

try:
    while True:
        match input():
            case "on":
                ctrl.turn_on()
            case "off":
                ctrl.turn_off()
finally:
    ctrl.close()
