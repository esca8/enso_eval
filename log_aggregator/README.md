# Log Aggregator

## Install Hyperscan

Start by installing the hyperscan dependencies.

```bash
sudo apt update
sudo apt install ragel libboost-dev cmake ninja-build libpcap-dev
```

Now compile hyperscan.

```bash
mkdir -p external
cd external
git clone https://github.com/intel/hyperscan.git
cd hyperscan
mkdir build
cd build
cmake -GNinja -DCMAKE_BUILD_TYPE=RelWithDebInfo ..
ninja
```

And install it.

```bash
sudo ninja install
```

## Extract logs and regex from fail2ban

Start by cloning the fail2ban repository to a suitable location:

```bash
git clone git@github.com:fail2ban/fail2ban.git
```

To extract regex:

```bash
log_aggregator/tools/extract_fail2ban_regex.py <fail2ban path>/config/filter.d log_aggregator/tools/log_regex.txt
```

To extract logs:

```bash
log_aggregator/tools/extract_fail2ban_logs.py <fail2ban path>/fail2ban/tests/files/logs log_aggregator/tools/logs.txt
```
