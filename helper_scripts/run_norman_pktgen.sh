#!/usr/bin/env bash

# exit when error occurs
set -e

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd $SCRIPT_DIR
source env.sh

PCAP=$1
CORE=$2
RATE_NUM=$3
RATE_DEN=$4
NB_QUEUES=$5
NB_PKTS=$6

cd $HOME/norman/software
# sudo LD_LIBRARY_PATH=./norman gdb --args ./pktgen $PCAP $CORE $RATE_NUM \
#     $RATE_DEN $NB_QUEUES $NB_PKTS
sudo LD_LIBRARY_PATH=./norman ./pktgen $PCAP $CORE $RATE_NUM $RATE_DEN \
    $NB_QUEUES $NB_PKTS
