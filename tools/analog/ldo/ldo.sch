v {xschem version=3.4.4 file_version=1.2}
G {}
K {}
V {}
S {}
E {}
C {sky130_fd_pr/nfet_01v8.sym} 60 230 0 0 {name=M6 L=1 W=2 nf=1 mult=1 model=nfet_01v8 spiceprefix=X}
C {sky130_fd_pr/nfet_01v8.sym} 220 230 0 0 {name=M5 L=1 W=32 nf=16 mult=1 model=nfet_01v8 spiceprefix=X}
C {sky130_fd_pr/nfet_01v8.sym} 100 100 0 0 {name=M1 L=1 W=10 nf=2 mult=1 model=nfet_01v8 spiceprefix=X}
C {sky130_fd_pr/nfet_01v8.sym} 300 100 0 0 {name=M2 L=1 W=10 nf=2 mult=1 model=nfet_01v8 spiceprefix=X}
C {sky130_fd_pr/pfet_01v8.sym} 100 -100 0 0 {name=M3 L=1 W=20 nf=4 mult=1 model=pfet_01v8 spiceprefix=X}
C {sky130_fd_pr/pfet_01v8.sym} 300 -100 0 0 {name=M4 L=1 W=20 nf=4 mult=1 model=pfet_01v8 spiceprefix=X}
C {sky130_fd_pr/pfet_01v8.sym} 500 -100 0 0 {name=MP L=0.3 W=20 nf=20 mult=60 model=pfet_01v8 spiceprefix=X}
C {sky130_fd_pr/res_xhigh_po_0p69.sym} 700 0 0 0 {name=R1 L=23 model=res_xhigh_po_0p69 spiceprefix=X mult=1}
C {sky130_fd_pr/res_xhigh_po_0p69.sym} 700 60 0 0 {name=R2A L=23 model=res_xhigh_po_0p69 spiceprefix=X mult=1}
C {sky130_fd_pr/res_xhigh_po_0p69.sym} 700 120 0 0 {name=R2B L=23 model=res_xhigh_po_0p69 spiceprefix=X mult=1}
C {sky130_fd_pr/res_xhigh_po_0p69.sym} 700 180 0 0 {name=R2C L=23 model=res_xhigh_po_0p69 spiceprefix=X mult=1}
N 120 -100 120 -130 {}
N 120 -130 120 -160 {}
N 120 -160 320 -160 {}
N 320 -160 520 -160 {}
N 520 -160 520 -130 {}
N 520 -130 520 -100 {}
N 320 -100 320 -130 {}
N 320 -130 320 -160 {}
N 120 -70 120 -40 {}
N 120 -40 120 70 {}
N 80 -100 60 -100 {}
N 60 -100 60 -40 {}
N 60 -40 120 -40 {}
N 120 -40 260 -40 {}
N 260 -40 260 -100 {}
N 260 -100 280 -100 {}
N 320 -70 320 -20 {}
N 320 -20 320 70 {}
N 320 -20 480 -20 {}
N 480 -20 480 -100 {}
N 120 130 120 160 {}
N 120 160 240 160 {}
N 240 160 320 160 {}
N 320 160 320 130 {}
N 240 160 240 200 {}
N 240 230 240 260 {}
N 240 260 240 330 {}
N 240 330 80 330 {}
N 80 330 80 260 {}
N 80 260 80 230 {}
N 80 260 80 330 {}
N 40 230 20 230 {}
N 20 230 20 180 {}
N 20 180 80 180 {}
N 80 180 80 200 {}
N 200 230 150 230 {}
N 150 230 150 180 {}
N 150 180 80 180 {}
N 520 -70 520 -50 {}
N 520 -50 700 -50 {}
N 700 -50 700 -30 {}
N 680 0 680 60 {}
N 680 60 680 120 {}
N 680 120 680 180 {}
N 680 180 680 210 {}
N 680 210 700 210 {}
C {devices/lab_pin.sym} 20 180 0 0 {name=l_ibias_20_180 lab=ibias}
C {devices/lab_pin.sym} 80 100 0 0 {name=l_vfb_80_100 lab=vfb}
C {devices/lab_pin.sym} 80 330 0 0 {name=l_vss_80_330 lab=vss}
C {devices/lab_pin.sym} 120 -160 0 0 {name=l_vin_120_-160 lab=vin}
C {devices/lab_pin.sym} 120 -40 0 0 {name=l_d1_120_-40 lab=d1}
C {devices/lab_pin.sym} 120 100 0 0 {name=l_vss_120_100 lab=vss}
C {devices/lab_pin.sym} 240 160 0 0 {name=l_tail_240_160 lab=tail}
C {devices/lab_pin.sym} 280 100 0 0 {name=l_vref_280_100 lab=vref}
C {devices/lab_pin.sym} 320 -20 0 0 {name=l_vg_320_-20 lab=vg}
C {devices/lab_pin.sym} 320 100 0 0 {name=l_vss_320_100 lab=vss}
C {devices/lab_pin.sym} 680 210 0 0 {name=l_vss_680_210 lab=vss}
C {devices/lab_pin.sym} 700 -50 0 0 {name=l_vout_700_-50 lab=vout}
C {devices/lab_pin.sym} 700 30 0 0 {name=l_vfb_700_30 lab=vfb}
C {devices/lab_pin.sym} 700 90 0 0 {name=l_nr1_700_90 lab=nr1}
C {devices/lab_pin.sym} 700 150 0 0 {name=l_nr2_700_150 lab=nr2}
C {devices/iopin.sym} -300 0 0 0 {name=p_vin lab=vin}
C {devices/ipin.sym} -300 200 0 0 {name=p_vref lab=vref}
C {devices/ipin.sym} -300 400 0 0 {name=p_ibias lab=ibias}
C {devices/opin.sym} -300 600 0 0 {name=p_vout lab=vout}
C {devices/iopin.sym} -300 800 0 0 {name=p_vss lab=vss}
