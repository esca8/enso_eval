#!/usr/bin/env bash

# exit when error occurs
set -e

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd $SCRIPT_DIR
source env.sh

CORE=$1
PORT=$2
NB_RULES=$3
NB_QUEUES=$4
NB_CYCLES=$5

cd $HOME/frontdoor/front_door_rtl/software
sudo LD_LIBRARY_PATH=./fd ./app $CORE $PORT $NB_RULES $NB_QUEUES $NB_CYCLES
