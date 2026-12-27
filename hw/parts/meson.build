# Board parts that more than one radio carries (the RX-8803 RTC is on both the
# IC-7300 and IC-9700 RIIC1 at 0x32; the GPIO bit-bang I2C master serves the IC-705's
# and IC-9700's settings EEPROMs). Not chip models -- a machine attaches them --
# but shared, so they don't live under any one machines/<radio>/hw.
arm_common_ss.add(when: 'CONFIG_RZA1H', if_true: [icom_dep, files(
  'rx8803.c', 'i2c_gpio_bitbang.c', 'fpctl.c', 'lan8710.c',
)])
