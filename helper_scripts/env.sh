#!/usr/bin/env bash

if [ $(hostname) = scotchbuild500g ]; then
    export INTELFPGAOCLSDKROOT="/home/common/intelFPGA_pro/19.3/hld"
    export QUARTUS_ROOTDIR="/home/common/intelFPGA_pro/19.3/quartus"
    export QSYS_ROOTDIR="/home/common/intelFPGA_pro/19.3/qsys/bin"
    export IP_ROOTDIR="/home/common/intelFPGA_pro/19.3/ip/"
    export PATH=/home/common/intelFPGA_pro/19.3/quartus/bin:$PATH
    export PATH=/home/common/intelFPGA_pro/19.3/modelsim_ase/linuxaloem:$PATH
    export PATH=/home/common/intelFPGA_pro/19.3/quartus/sopc_builder/bin:$PATH
    export LM_LICENSE_FILE=5281@altera-lic.ece.cmu.edu:$LM_LICENSE_FILE
elif [ $(hostname) = mxhost ]; then
    export INTELFPGAOCLSDKROOT="/home/zzhao1/intelFPGA_pro/19.3/hld"
    export QUARTUS_ROOTDIR="/home/zzhao1/intelFPGA_pro/19.3/quartus"
    export QSYS_ROOTDIR="/home/zzhao1/intelFPGA_pro/19.3/qsys/bin"
    export IP_ROOTDIR="/home/zzhao1/intelFPGA_pro/19.3/ip/"
    export PATH=/home/zzhao1/intelFPGA_pro/19.3/quartus/bin:$PATH
    export PATH=/home/zzhao1/intelFPGA_pro/19.3/modelsim_ase/linuxaloem:$PATH
    export PATH=/home/zzhao1/intelFPGA_pro/19.3/quartus/sopc_builder/bin:$PATH
    export LM_LICENSE_FILE=5281@altera-lic.ece.cmu.edu:$LM_LICENSE_FILE
else
	echo "hostname not found"
fi

# dpdk
export RTE_TARGET=x86_64-native-linux-gcc
export RTE_SDK=/home/sadok/dpdk/
