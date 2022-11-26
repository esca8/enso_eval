#!/bin/bash

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"

# Enable msr kernel module.
sudo modprobe msr

# Setting scaling_governor to performance for the first 8 cores.
echo performance | tee /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu1/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu2/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu3/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu4/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu5/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu6/cpufreq/scaling_governor
echo performance | tee /sys/devices/system/cpu/cpu7/cpufreq/scaling_governor

# DDIO Bench.
cd $SCRIPT_DIR/tools/ddio-bench
make

# Maglev.
cd $SCRIPT_DIR/maglev
rm -rf build_release
mkdir -p build_release
cd build_release
cmake -DCMAKE_BUILD_TYPE=Release ..
make

# Norman baseline.
cd $SCRIPT_DIR/NormanBaseline
rm -rf build
mkdir -p build
cd build
cmake ..
make

# Bind E810 to DPDK.
sudo modprobe uio_pci_generic
sudo dpdk-devbind.py -b uio_pci_generic 17:00.1
