#!/usr/bin/env bash

# exit when error occurs
set -e

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd $SCRIPT_DIR
source env.sh

cd $HOME/norman/software/norman/kernel/linux/
sudo ./install
cd $HOME/norman/software
make clean
make DSC_BUF_SIZE=$1 PKT_BUF_SIZE=$2 BATCH_SIZE=$3 LATENCY_OPT=$4
