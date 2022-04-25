#/usr/bin/env bash

if [[ "$EUID" -ne 0 ]]
  then echo "Needs to run as root"
  exit
fi

echo performance | tee /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu1/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu2/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu3/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu4/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu5/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu6/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu7/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu8/cpufreq/scaling_governor

# Needed for PCM.
modprobe msr

# Load Norman kernel module first (This ensures the FPGA will map to /dev/uio0).
cd $HOME/norman/software/norman/kernel/linux
./load
cd -

# Then, do stuff needed for DPDK.
modprobe uio_pci_generic
dpdk-devbind.py -b uio_pci_generic 17:00.1
