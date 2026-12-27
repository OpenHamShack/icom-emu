# Renesas RZ/A1 SoC peripheral models shared by every Icom machine.
# Built through qemu/setup.sh, which links this directory into
# qemu-src/hw/arm/icom/rza1 and defines icom_dep.
arm_common_ss.add(when: 'CONFIG_RZA1H', if_true: [icom_dep, files(
  'adc.c', 'dmac.c', 'ether.c', 'gpio.c', 'l2c.c', 'mmc.c', 'mtu2.c', 'openvg.c', 'ostm.c',
  'riic_v2.c', 'rspi_v2.c', 'rza1_soc.c', 'scif.c', 'sdhi.c',
  'spibsc.c', 'ssif.c', 'stbc.c', 'usb.c', 'vdc5.c', 'wdt.c',
)])
