# IC-9700 machine (icom-ic9700) and its board models. Built through
# qemu/setup.sh, which links this directory into qemu-src/hw/arm/icom/ic9700.
arm_common_ss.add(when: 'CONFIG_RZA1H', if_true: [icom_dep, files(
  'ic9700.c', 'ic9700_cs2.c', 'ic9700_dvdsp.c', 'ic9700_scif3unit.c', 'ic9700_fpga.c',
  'ic9700_audio.c', 'ic9700_front.c',
)])
