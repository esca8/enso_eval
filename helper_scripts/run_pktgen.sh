#!/usr/bin/env bash

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd $SCRIPT_DIR
source env-pktgen.sh

cd $1

sudo sh -c "echo $2 > rate.txt"
sudo sh -c "echo $3 > pkt_size.txt"
sudo sh -c "echo $4 > duration.txt"

sudo ./app/x86_64-native-linuxapp-gcc/pktgen -l 2-3 -n 4 \
    -w 01:00.0 -m 500 --file-prefix pktgen2 --proc-type=primary -- -T \
    -m "[:3].0" -l log.txt -f $SCRIPT_DIR/../set_pktgen.lua
