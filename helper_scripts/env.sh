#!/usr/bin/env bash

export INTELFPGAOCLSDKROOT="/home/common/intelFPGA_pro/19.3/hld"
export QUARTUS_ROOTDIR="/home/common/intelFPGA_pro/19.3/quartus"
export QSYS_ROOTDIR="/home/common/intelFPGA_pro/19.3/qsys/bin"
export IP_ROOTDIR="/home/common/intelFPGA_pro/19.3/ip/"
export PATH=/home/common/intelFPGA_pro/19.3/quartus/bin:$PATH
export PATH=/home/common/intelFPGA_pro/19.3/modelsim_ase/linuxaloem:$PATH
export PATH=/home/common/intelFPGA_pro/19.3/quartus/sopc_builder/bin:$PATH
export LM_LICENSE_FILE=5281@altera-lic.ece.cmu.edu:$LM_LICENSE_FILE

# dpdk
export RTE_TARGET=x86_64-native-linux-gcc
export RTE_SDK=/home/sadok/dpdk/
