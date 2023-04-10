
# Ensō Evaluation

Here you will find the scripts and instructions to run the experiments in Ensō's evaluation.

You need two or three machines to run the experiments.
- **DUT:** This is the machine with the "design under test."
- **Packet Generator:** This is the machine that will generate traffic and receive it back from the DUT.
- **Client:** This is the machine that will run the experiment script. It may be any of the other two machines or, for instance, your laptop.

## Dependencies

Both the DUT and Packet Generator machines should be able to run Ensō. Refer to Ensō's [README](enso/README.md#dependencies) for its dependencies. In addition, the client machine should have `python3.9` or later installed as well as `rsync` and `ssh`.

If Python3.9 or later is not available in your operating system, you may install the latest python through [homebrew](https://brew.sh/) or [pyenv](https://github.com/pyenv/pyenv).

## Configurations

We run experiments under two configurations:

- **Configuration 1 (Stratix 10 to Stratix 10):** In this configuration both the DUT machine and the Packet Generator machine should be equipped with an Intel Stratix 10 MX FPGA and be connected back to back.

- **Configuration 2 (Stratix 10 to E810):** In this configuration the DUT machine should be equipped with an Intel E810 NIC and the Packet Generator machine should be equipped with an Intel Stratix 10 MX FPGA and be connected back to back.

We use configuration 1 to profile Ensō and configuration 2 to profile the E810.

## SSH Connectivity

You should be able to access both the DUT and the Packet Generator machines from the Client machine using key-based SSH with a passwordless key. The experiment script does not support SSH Agent so you must make sure that you specify the complete configuration in the `~/.ssh/config` file in the client machine. For example:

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

You will use the host name defined in the `~/.ssh/config` file to specify the DUT and Packet Generator machines in the experiment script (In the example above that would be `host_1` and `host_2`).

## Setup

Once you have all the required dependencies and SSH connectivity setup to all machines. You can automatically setup the experiment environment by running the `setup.sh` script in the **client** machine.

The script can take as argument either a path to the bitstream to be used in the experiments or `download` to automatically download the appropriate bitstream. For example:

```bash
./setup.sh download
```

The script will also automatically install the dependencies needed in client machine and pre-populate the `experiment_config.toml` configuration file.

After running the script you should edit the `experiment_config.toml` file to specify the host names of the DUT and Packet Generator machines as well as other details about the environment such as PCIe addresses for the different devices as well as the USB address used to program the FPGA. (We refer to this as FPGA ID in the configuration file.)

## Running Experiments

After you have edited the configuration file to reflect your environment, you can now use the `experiment.py` script to run the experiments.

The script will automatically copy the repository to the DUT and Packet Generator machines, run the setup on these machines, and run the experiments. It is also able to automatically restart from where it left off in case it is interrupted.

### Profiling Ensō (Configuration 1)

To run the experiments with Ensō, make sure that the testbed is set to configuration 1 (Stratix 10 to Stratix 10) and that the `experiment_config.toml` file reflects your environment. Then, run the `experiment.py` script without any options. You should specify a path in the client machine to save the results from the experiments. For instance, you may run:

```bash
python3 experiment.py ~/reviewer_X/data
```

This will run the experiments and save the results in the `~/reviewer_X/data` directory.

### Profiling the E810 (Configuration 2)

To run the experiments with the E810, make sure that the testbed is set to configuration 2 (Stratix 10 to E810) and that the `experiment_config.toml` file reflects your environment. Then, run the `experiment.py` script with the `--dpdk e810` option. As with the Ensō experiments, you should specify a path in the client machine to save the results from the experiments (it may be the same as the one with configuration 1). For instance, you may run:

```bash
python3 experiment.py ~/reviewer_X/data --dpdk e810
```

This will run the experiments and save the results in the `~/reviewer_X/data` directory.

### Running multiple iterations

You may also specify the number of iterations to run each experiment by using the `--iters` option. For example, to run each experiment 10 times, run:

```bash
python3 experiment.py <out_data_dir> --iters 10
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
