// $_DLATCH_* -> gf180mcu_fd_sc_mcu7t5v0 latches. open_pdks has no gf180 latch_map.v (none at the pinned hash
// 54435919abffb937387ec956209f9cf5fd2dfbee), so this one is written from the cell library
// (google/globalfoundries-pdk-libs-gf180mcu_fd_sc_mcu7t5v0, cells/lat*/..._1.functional.v and the tt_025C_5v00 liberty
// `latch` groups): every latch there is active-high enable (`enable : "E"`), and resets/sets are active-low (`clear : 
// "(!RN)"`, `preset : "(!SETN)"`). So:
//   $_DLATCH_P_   -> latq_1   (E, D, Q)
//   $_DLATCH_PN0_ -> latrnq_1 (RN low clears)    $_DLATCH_PN1_ -> latsnq_1 (SETN low sets)
//   negative-enable (N*) and active-high reset/set (*P*) variants put an inverter in front of the pin
//   (`~` becomes $not here and is mapped by simplemap + abc afterwards).
// Only _1 drive strengths, none of them in no_synth.cells; the resizer picks other drives in P&R.
// Checked by ../test_gf180_latch_map.py: all ten primitives below, synthesized and simulated (functional models, no
// timing) against the foundry cells. $_DLATCHSR_* (set and reset together) is not mapped.
// Behavioural RTL latches with reset normally do not reach these reset entries: Yosys builds the reset from gates in
// front of a plain latch (latq_1).

module \$_DLATCH_P_ (input E, input D, output Q);
  gf180mcu_fd_sc_mcu7t5v0__latq_1 _TECHMAP_DLATCH_P (.E(E), .D(D), .Q(Q));
endmodule

module \$_DLATCH_N_ (input E, input D, output Q);
  gf180mcu_fd_sc_mcu7t5v0__latq_1 _TECHMAP_DLATCH_N (.E(~E), .D(D), .Q(Q));
endmodule

module \$_DLATCH_PN0_ (input E, input R, input D, output Q);
  gf180mcu_fd_sc_mcu7t5v0__latrnq_1 _TECHMAP_DLATCH_PN0 (.E(E), .D(D), .RN(R), .Q(Q));
endmodule

module \$_DLATCH_NN0_ (input E, input R, input D, output Q);
  gf180mcu_fd_sc_mcu7t5v0__latrnq_1 _TECHMAP_DLATCH_NN0 (.E(~E), .D(D), .RN(R), .Q(Q));
endmodule

module \$_DLATCH_PP0_ (input E, input R, input D, output Q);
  gf180mcu_fd_sc_mcu7t5v0__latrnq_1 _TECHMAP_DLATCH_PP0 (.E(E), .D(D), .RN(~R), .Q(Q));
endmodule

module \$_DLATCH_NP0_ (input E, input R, input D, output Q);
  gf180mcu_fd_sc_mcu7t5v0__latrnq_1 _TECHMAP_DLATCH_NP0 (.E(~E), .D(D), .RN(~R), .Q(Q));
endmodule

module \$_DLATCH_PN1_ (input E, input R, input D, output Q);
  gf180mcu_fd_sc_mcu7t5v0__latsnq_1 _TECHMAP_DLATCH_PN1 (.E(E), .D(D), .SETN(R), .Q(Q));
endmodule

module \$_DLATCH_NN1_ (input E, input R, input D, output Q);
  gf180mcu_fd_sc_mcu7t5v0__latsnq_1 _TECHMAP_DLATCH_NN1 (.E(~E), .D(D), .SETN(R), .Q(Q));
endmodule

module \$_DLATCH_PP1_ (input E, input R, input D, output Q);
  gf180mcu_fd_sc_mcu7t5v0__latsnq_1 _TECHMAP_DLATCH_PP1 (.E(E), .D(D), .SETN(~R), .Q(Q));
endmodule

module \$_DLATCH_NP1_ (input E, input R, input D, output Q);
  gf180mcu_fd_sc_mcu7t5v0__latsnq_1 _TECHMAP_DLATCH_NP1 (.E(~E), .D(D), .SETN(~R), .Q(Q));
endmodule
