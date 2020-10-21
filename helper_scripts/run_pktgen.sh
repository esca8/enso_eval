#!/usr/bin/env bash

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd $SCRIPT_DIR
source env-pktgen.sh

cd $PKTGEN_DIR

# port 0
sudo ./app/x86_64-native-linuxapp-gcc/pktgen -l 0-3 -n 4 -w 01:00.0 -m 500 \
    --file-prefix pktgen-auto --proc-type=primary -- -T -m "[:1-3].0" \
    -l log.txt -f $SCRIPT_DIR/pktgen_cfg.pkt

# port 1
# sudo ./app/x86_64-native-linuxapp-gcc/pktgen -l 0-3 -n 4 -w 01:00.01 -m 500 \
#     --file-prefix pktgen-auto --proc-type=primary -- -T -m "[:1-3].0" \
#     -l log.txt -f $SCRIPT_DIR/pktgen_cfg.pkt
