# Build-time smoke for the image's Magic on the pinned sky130A tech (run by images/tools-sky130.Dockerfile).
# Same steps as tools/analog/dev/real_tool_check.py: generate a device, write GDS, read it back, extract SPICE.
# Any crash (apt's 8.3.105 segfaults here) gives a non-zero exit; MAGIC_SMOKE_OK is printed only if every step ran.
load TOP -quiet
box 0 0 0 0
magic::gencell sky130::sky130_fd_pr__nfet_01v8 inst0 w 1.0 l 0.15 nf 1 \
  diffcov 100 polycov 100 guard 1 compatible 0
select top cell
save TOP
gds write smoke.gds
gds read smoke.gds
load TOP
extract do local
extract all
ext2spice lvs
ext2spice -o smoke.spice
puts MAGIC_SMOKE_OK
quit -noprompt
