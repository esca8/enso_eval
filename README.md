
# Ensō Evaluation

Ensō is a high-performance streaming interface for NIC-application communication. Here you will find the scripts and instructions to run the experiments in the [OSDI '23](https://www.usenix.org/conference/osdi23) paper. We also include the applications modified to use Ensō that we use as part of the evaluation. Refer to the [Ensō repository](https://github.com/crossroadsfpga/enso/) for Ensō's source code and to the [Ensō documentation](https://crossroadsfpga.github.io/enso/) for more information on how to use Ensō for your own projects.

You need two or three machines to run the experiments.
- **DUT:** This is the machine with the "design under test."
- **Packet Generator:** This is the machine that will generate traffic and receive it back from the DUT.
- **Client:** This is the machine that will run the experiment script. It may be the same as the packet generator machine or, for instance, your laptop.

## Dependencies

Both the DUT and Packet Generator machines should be able to run Ensō. Refer to Ensō's [Setup](https://crossroadsfpga.github.io/enso/getting_started/) for its dependencies. If the DUT and the Packet Generator machines are running Ubuntu, the `experiment.py` script will attempt to automatically install the dependencies for you.

In addition, the client machine should have `python3.9` or later installed as well as `rsync` and `ssh`. These are **not** automatically installed by the experiment script.

If Python3.9 or later is not available in your operating system, you may install the latest python through [homebrew](https://brew.sh/) or [pyenv](https://github.com/pyenv/pyenv).

The DUT machine must also have DPDK 20.11 installed. Refer to [DPDK's documentation](https://doc.dpdk.org/guides-20.11/linux_gsg/index.html) for instructions on how to install it.

## Configurations

We run experiments under two configurations:

- **Configuration 1 (Stratix 10 to Stratix 10):** In this configuration both the DUT machine and the Packet Generator machine should be equipped with an Intel Stratix 10 MX FPGA and be connected back to back.

- **Configuration 2 (Stratix 10 to E810):** In this configuration the DUT machine should be equipped with an Intel E810 NIC and the Packet Generator machine should be equipped with an Intel Stratix 10 MX FPGA and be connected back to back.

We use configuration 1 to profile Ensō and configuration 2 to profile the E810.

## SSH Connectivity

You should be able to access both the DUT and the Packet Generator machines from the Client machine using key-based SSH with a passwordless key. The experiment script does not support SSH Agent so you must make sure that you specify the complete configuration in the `~/.ssh/config` file in the client machine. For example:

```
Host host_a
    HostName host1.example.com
    User user
    IdentityFile ~/.ssh/id_rsa

Host host_b
    HostName host2.example.com
    User user
    IdentityFile ~/.ssh/id_rsa
```

You will use the host name defined in the `~/.ssh/config` file to specify the DUT and Packet Generator machines in the experiment script (In the example above that would be `host_a` and `host_b`).

## Setup

Once you have all the required client dependencies and SSH connectivity setup to all machines you are ready to setup the experiment environment. Start by cloning this repository in the **client** machine, if you haven't already:

```bash
git clone https://github.com/crossroadsfpga/enso_eval
cd enso_eval
```

With the repository cloned, you can automatically setup the experiment environment by running the `setup.sh` script in the client machine. The script can take as argument either a path to the bitstream to be used in the experiments[^1] or `--download` to automatically download the appropriate bitstream from Ensō's git repository. For example:

```bash
./setup.sh --download
```

[^1]: Refer to the [Ensō documentation](https://crossroadsfpga.github.io/enso/) for more information on how to build the bitstream.

The script will also automatically clone the Ensō repository, install some python dependencies needed in the client machine and pre-populate the `experiment_config.toml` configuration file.

After running the script you should edit the generated `experiment_config.toml` file to specify the host names of the DUT and Packet Generator machines as well as other details about the environment such as PCIe addresses and FPGA IDs. Refer to the comments on the configuration file itself for more details about each option that you need to configure.

## Running Experiments

After you have edited the configuration file to reflect your environment, you can now use the `experiment.py` script to run the experiments.

The script will automatically copy the repository to the DUT and Packet Generator machines, run the setup on these machines, and run the experiments. It is also able to automatically restart from where it left off in case it is interrupted.

### Profiling Ensō (Configuration 1)

To run the experiments with Ensō, make sure that the testbed is set to configuration 1 (Stratix 10 to Stratix 10) and that the `experiment_config.toml` file reflects your environment. Then, run the `experiment.py` script without any options. You should specify a path in the client machine to save the results from the experiments. For instance, you may run:

```bash
python3 experiment.py ~/data
```

This will run the experiments and save the results in the `~/data` directory.

### Profiling the E810 (Configuration 2)

To run the experiments with the E810 NIC, make sure that the testbed is set to configuration 2 (Stratix 10 to E810)[^2] and that the `experiment_config.toml` file reflects your environment. Then, run the `experiment.py` script with the `--dpdk e810` option. As with the Ensō experiments, you should specify a path in the client machine to save the results from the experiments (it may be the same as the one with configuration 1). For instance, you may run:

```bash
python3 experiment.py ~/data --dpdk e810
```

[^2]: Note that this may require physical changes to the testbed.

This will run the experiments and save the results in the `~/data` directory.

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

## Plots

Once you have finished running the desired experiments, you may plot the results using the `paper_plots.py` script.
### Dependencies

Besides the dependencies in `requirements.txt`, you also need LaTeX to generate the plots.

On Ubuntu, you may install the required dependencies by running:

```bash
sudo apt install texlive-latex-base texlive-latex-extra texlive-fonts-recommended texlive-fonts-extra cm-super dvipng
python3 -m pip install -r requirements.txt
```

### Generating the plots

To generate the plots, run:

```bash
python3 paper_plots.py <data_dir> <plots_dir>
```

Where `<data_dir>` is the directory where the results from the experiments are stored and `<plots_dir>` is the directory where the plots will be saved. If the plots directory does not exist, it will be created.

This will produce all plots for which there is data in the data directory. If you want to generate only a specific plot, you may specify the plot name as arguments to the script. For example, to generate only the plot for RTT vs. load with prefetched notifications, run:

```bash
python3 paper_plots.py <data_dir> <plots_dir> --pick rtt_vs_load_pref_notif
```
