#!/usr/bin/env bash

# exit when error occurs
set -e

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd $SCRIPT_DIR
source env.sh

CORE=$1
PORT=$2
NB_QUEUES=$3
NB_CYCLES=$4

cd $HOME/norman/software
# sudo LD_LIBRARY_PATH=./norman ./app $CORE $PORT $NB_QUEUES $NB_CYCLES

sudo LD_LIBRARY_PATH=./norman ./app_event $CORE $PORT $NB_QUEUES $NB_CYCLES
# sudo LD_LIBRARY_PATH=./norman gdb --args ./app_event $CORE $PORT $NB_QUEUES $NB_CYCLES
# sudo LD_LIBRARY_PATH=./norman ~/pmu-tools/toplev --core C0 --delay 5000 ./app_event $CORE $PORT $NB_QUEUES $NB_CYCLES
# sudo LD_LIBRARY_PATH=./norman ~/pmu-tools/ocperf mem -C 0 record ./app_event $CORE $PORT $NB_QUEUES $NB_CYCLES
