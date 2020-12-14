#!/usr/bin/env bash

# exit when error occurs
set -e

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd $SCRIPT_DIR
source env.sh

cd $HOME/frontdoor/front_door_rtl/software/fd/kernel/linux/
sudo ./install
cd $HOME/frontdoor/front_door_rtl/software
make clean
make F2C_DSC_BUF_SIZE=$1 F2C_PKT_BUF_SIZE=$2 BATCH_SIZE=$3
