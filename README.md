
# Ensō Evaluation

You need three machines to run the experiments.
- **DUT:** This is the machine with the "design under test."
- **Packet Generator:** This is the machine that will generate traffic and receive it back from the DUT.
- **Client:** This is the machine that will run the experiment script. For instance, this can be your laptop.

## Configurations

We run experiments under two configurations:

- **Configuration 1 (Stratix 10 to Stratix 10):** In this configuration both the DUT machine and the Packet Generator machine should be equipped with an Intel Stratix 10 MX FPGA and be connected back to back.

- **Configuration 2 (Stratix 10 to E810):** In this configuration the DUT machine should be equipped with an Intel E810 NIC and the Packet Generator machine should be equipped with an Intel Stratix 10 MX FPGA and be connected back to back.

We use configuration 1 to profile Ensō and configuration 2 to profile the E810.

## Connectivity

You should be able to access both the DUT and the Packet Generator machines from the Client machine using SSH without password. The experiment script does not support SSH Agent so you must make sure that you specify the complete configuration in the `~/.ssh/config` file in the client machine. For example:

```
Host host_1
    HostName host1.example.com
    User user
    IdentityFile ~/.ssh/id_rsa

Host host_2
    HostName host2.example.com
    User user
    IdentityFile ~/.ssh/id_rsa
```

You will use the host name defined in the `~/.ssh/config` file to specify the DUT and Packet Generator machines in the experiment script (`host_1` and `host_2` in the example above).

## Setup

### DUT and Packet Generator Machines

You should setup the DUT and Packet Generator machines in the same way. Make sure that each machine has a copy of the ensō repository and follow the setup instructions in the README file.

### Client Machine

In the client machine, install the Ensō frontend by running:

```bash
cd <path to enso repo in the client machine>
python3 -m pip install -e frontend
```

Also make sure to install the requirements in the client machine:

```bash
python3 -m install -r requirements.txt
```

### Run setup script

Before running the experiments, you may want to run the `setup.sh` script manually on both the DUT and Packet Generator machines to make sure everything compiles and that no other error occurs. You can run the script as follows:

```bash
cd <path to enso repo in the DUT or Packet Generator machine>
./setup.sh
```

## Running

FIXME: The experiment script currently has some hardcoded values that need to be changed before running.

To run the experiments with Ensō (configuration 1), run the following command:

```bash
python3 experiment.py <out_data_dir>
```

To run the experiments with the E810 (configuration 2), run the following command:

```bash
python3 experiment.py <out_data_dir> --dpdk e810
```

### Logs

You may watch the logs while the experiments are running to see what is being executed in either the DUT or Packet Generator machines.

To watch the logs from the DUT machine, run (from the client machine):

```bash
tail -f dut.log
```

To watch the logs from the Packet Generator machine, run (from the client machine):

```bash
tail -f pktgen.log
```
