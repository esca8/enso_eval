#!/bin/bash

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"

# Enable msr kernel module.
sudo modprobe msr

# DDIO Bench
cd $SCRIPT_DIR/tools/ddio-bench
make

# Maglev
cd $SCRIPT_DIR/maglev
mkdir -p build
cd build
cmake ..
make

# Norman baseline
cd $SCRIPT_DIR/NormanBaseline
mkdir -p build
cd build
cmake ..
make
