# IC-7300 machine (icom-ic7300) and its board models: the IF-DSP behind SCIF5,
# the front panel behind SCIF3,
# the scope FPGA behind RSPI2, the RX-8803 RTC on RIIC1, the band-switch
# shift registers and DAC on port 2, the antenna tuner unit, and the live-receiver
# input (rf.c).
arm_common_ss.add(when: 'CONFIG_RZA1H', if_true: [icom_dep, files(
  'ic7300.c', 'dsp.c', 'fake_dsp.c', 'fake_fpga.c', 'frontpanel.c',
  'sr595.c', 'tuner.c', 'rf.c', 'ic7300_fpctl.c', 'fw_profile.c',
)])
