# IC-705 machine (icom-ic705) and its board models. Built through
# qemu/setup.sh, which links this directory into qemu-src/hw/arm/icom/ic705.
arm_common_ss.add(when: 'CONFIG_RZA1H', if_true: [icom_dep, files(
  'ic705.c', 'ic705_i2c.c', 'rx8130.c', 'tsc2046.c', 'subcpu.c', 'dspfpga.c',
  'fpgacfg.c', 'dvdsp.c', 'audio.c', 'ic705_fpctl.c', 'ifdspboot.c', 'cc3120.c',
  'gnss.c', 'btmodule.c',
)])
