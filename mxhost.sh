#/usr/bin/env bash

if [ "$EUID" -ne 0 ]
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

# Setup hugepages.
mkdir -p /mnt/huge
(mount | grep /mnt/huge) > /dev/null || mount -t hugetlbfs hugetlbfs /mnt/huge
for i in /sys/devices/system/node/node[0-9]*
do
	echo 16384 > "$i"/hugepages/hugepages-2048kB/nr_hugepages
done
