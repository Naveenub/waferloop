v {xschem version=3.4.4 file_version=1.2}
G {}
K {}
V {}
S {}
E {}
C {sky130_fd_pr/nfet_01v8.sym} 0 0 0 0 {name=M6 L=1 W=2 nf=1 mult=1 model=nfet_01v8 spiceprefix=X}
C {devices/lab_pin.sym} 20 -30 0 0 {name=l_XM6_20_-30 lab=ibias}
C {devices/lab_pin.sym} -20 0 0 0 {name=l_XM6_-20_0 lab=ibias}
C {devices/lab_pin.sym} 20 30 0 0 {name=l_XM6_20_30 lab=vss}
C {devices/lab_pin.sym} 20 0 0 0 {name=l_XM6_20_0 lab=vss}
C {sky130_fd_pr/nfet_01v8.sym} 260 0 0 0 {name=M5 L=1 W=32 nf=16 mult=1 model=nfet_01v8 spiceprefix=X}
C {devices/lab_pin.sym} 280 -30 0 0 {name=l_XM5_20_-30 lab=tail}
C {devices/lab_pin.sym} 240 0 0 0 {name=l_XM5_-20_0 lab=ibias}
C {devices/lab_pin.sym} 280 30 0 0 {name=l_XM5_20_30 lab=vss}
C {devices/lab_pin.sym} 280 0 0 0 {name=l_XM5_20_0 lab=vss}
C {sky130_fd_pr/nfet_01v8.sym} 520 0 0 0 {name=M1 L=1 W=10 nf=2 mult=1 model=nfet_01v8 spiceprefix=X}
C {devices/lab_pin.sym} 540 -30 0 0 {name=l_XM1_20_-30 lab=d1}
C {devices/lab_pin.sym} 500 0 0 0 {name=l_XM1_-20_0 lab=vfb}
C {devices/lab_pin.sym} 540 30 0 0 {name=l_XM1_20_30 lab=tail}
C {devices/lab_pin.sym} 540 0 0 0 {name=l_XM1_20_0 lab=vss}
C {sky130_fd_pr/nfet_01v8.sym} 780 0 0 0 {name=M2 L=1 W=10 nf=2 mult=1 model=nfet_01v8 spiceprefix=X}
C {devices/lab_pin.sym} 800 -30 0 0 {name=l_XM2_20_-30 lab=vg}
C {devices/lab_pin.sym} 760 0 0 0 {name=l_XM2_-20_0 lab=vref}
C {devices/lab_pin.sym} 800 30 0 0 {name=l_XM2_20_30 lab=tail}
C {devices/lab_pin.sym} 800 0 0 0 {name=l_XM2_20_0 lab=vss}
C {sky130_fd_pr/pfet_01v8.sym} 1040 0 0 0 {name=M3 L=1 W=20 nf=4 mult=1 model=pfet_01v8 spiceprefix=X}
C {devices/lab_pin.sym} 1060 30 0 0 {name=l_XM3_20_30 lab=d1}
C {devices/lab_pin.sym} 1020 0 0 0 {name=l_XM3_-20_0 lab=d1}
C {devices/lab_pin.sym} 1060 -30 0 0 {name=l_XM3_20_-30 lab=vin}
C {devices/lab_pin.sym} 1060 0 0 0 {name=l_XM3_20_0 lab=vin}
C {sky130_fd_pr/pfet_01v8.sym} 0 200 0 0 {name=M4 L=1 W=20 nf=4 mult=1 model=pfet_01v8 spiceprefix=X}
C {devices/lab_pin.sym} 20 230 0 0 {name=l_XM4_20_30 lab=vg}
C {devices/lab_pin.sym} -20 200 0 0 {name=l_XM4_-20_0 lab=d1}
C {devices/lab_pin.sym} 20 170 0 0 {name=l_XM4_20_-30 lab=vin}
C {devices/lab_pin.sym} 20 200 0 0 {name=l_XM4_20_0 lab=vin}
C {sky130_fd_pr/pfet_01v8.sym} 260 200 0 0 {name=MP L=0.3 W=20 nf=20 mult=60 model=pfet_01v8 spiceprefix=X}
C {devices/lab_pin.sym} 280 230 0 0 {name=l_XMP_20_30 lab=vout}
C {devices/lab_pin.sym} 240 200 0 0 {name=l_XMP_-20_0 lab=vg}
C {devices/lab_pin.sym} 280 170 0 0 {name=l_XMP_20_-30 lab=vin}
C {devices/lab_pin.sym} 280 200 0 0 {name=l_XMP_20_0 lab=vin}
C {sky130_fd_pr/res_xhigh_po_0p69.sym} 520 200 0 0 {name=R1 L=23 model=res_xhigh_po_0p69 spiceprefix=X mult=1}
C {devices/lab_pin.sym} 520 170 0 0 {name=l_XR1_0_-30 lab=vout}
C {devices/lab_pin.sym} 520 230 0 0 {name=l_XR1_0_30 lab=vfb}
C {devices/lab_pin.sym} 500 200 0 0 {name=l_XR1_-20_0 lab=vss}
C {sky130_fd_pr/res_xhigh_po_0p69.sym} 780 200 0 0 {name=R2A L=23 model=res_xhigh_po_0p69 spiceprefix=X mult=1}
C {devices/lab_pin.sym} 780 170 0 0 {name=l_XR2A_0_-30 lab=vfb}
C {devices/lab_pin.sym} 780 230 0 0 {name=l_XR2A_0_30 lab=nr1}
C {devices/lab_pin.sym} 760 200 0 0 {name=l_XR2A_-20_0 lab=vss}
C {sky130_fd_pr/res_xhigh_po_0p69.sym} 1040 200 0 0 {name=R2B L=23 model=res_xhigh_po_0p69 spiceprefix=X mult=1}
C {devices/lab_pin.sym} 1040 170 0 0 {name=l_XR2B_0_-30 lab=nr1}
C {devices/lab_pin.sym} 1040 230 0 0 {name=l_XR2B_0_30 lab=nr2}
C {devices/lab_pin.sym} 1020 200 0 0 {name=l_XR2B_-20_0 lab=vss}
C {sky130_fd_pr/res_xhigh_po_0p69.sym} 0 400 0 0 {name=R2C L=23 model=res_xhigh_po_0p69 spiceprefix=X mult=1}
C {devices/lab_pin.sym} 0 370 0 0 {name=l_XR2C_0_-30 lab=nr2}
C {devices/lab_pin.sym} 0 430 0 0 {name=l_XR2C_0_30 lab=vss}
C {devices/lab_pin.sym} -20 400 0 0 {name=l_XR2C_-20_0 lab=vss}
C {devices/iopin.sym} -300 0 0 0 {name=p_vin lab=vin}
C {devices/ipin.sym} -300 200 0 0 {name=p_vref lab=vref}
C {devices/ipin.sym} -300 400 0 0 {name=p_ibias lab=ibias}
C {devices/opin.sym} -300 600 0 0 {name=p_vout lab=vout}
C {devices/iopin.sym} -300 800 0 0 {name=p_vss lab=vss}
