#!/usr/bin/env bash

# Enable UIO module
#sudo modprobe uio_pci_generic

# Set Linux scaling governor to performance
echo performance | sudo tee /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor

# disable ASLR
echo 0 | sudo tee /proc/sys/kernel/randomize_va_space

# host-specific configurations
if [ $(hostname) = scotchbuild500g ]; then
	SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
	cd $SCRIPT_DIR
	source env.sh
elif [ $(hostname) = zzhao1-OptiPlex-9020 ]; then # pktgen
	:
else
	echo "hostname not found"
fi
