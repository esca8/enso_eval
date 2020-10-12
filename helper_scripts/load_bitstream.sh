#!/usr/bin/env bash

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd $SCRIPT_DIR
source env.sh

cd $HOME/frontdoor/front_door_rtl/hardware_test
./load_bitstream.sh $1
