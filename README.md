# Ensō Evaluation

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/crossroadsfpga/enso/osdi23ae/docs/assets/enso-white.svg">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/crossroadsfpga/enso/osdi23ae/docs/assets/enso-black.svg">
  <img align="right" width="200" alt="Enso" src="./docs/assets/enso-black.svg">
</picture>

Ensō is a high-performance streaming interface for NIC-application communication. Here you will find the scripts and instructions to run the experiments in the [OSDI '23](https://www.usenix.org/conference/osdi23) paper. We also include the applications modified to use Ensō that we use as part of the evaluation. Refer to the [Ensō repository](https://github.com/crossroadsfpga/enso/) for Ensō's source code and to the [Ensō documentation](https://crossroadsfpga.github.io/enso/) for more information on how to use Ensō for your own projects.

The instructions are split into two sections. The [first section](#getting-started-instructions) gives instructions on how to setup the environment and manually run an experiment using an echo server. The [second section](#detailed-instructions) gives instructions on how to automatically run experiments to verify the main claims in the paper.

 run the complete set of experiments.

## Getting Started Instructions

We now give instructions on how to setup the environment and run a simple echo server, feeding it packets generated from EnsōGen.

### Testbed

You need two or three machines to run the experiments.
- **DUT:** This is the machine with the "design under test."
- **Packet Generator:** This is the machine that will generate traffic and receive it back from the DUT.
- **Client:** This is the machine that will run the experiment script and coordinate both the DUT and the Packet Generator machines. It may be the same as the Packet Generator machine or, for instance, your laptop. The Client machine should have SSH access to both the DUT and the Packet Generator machines.

To profile Ensō, the DUT machine and the Packet Generator machine should be equipped with an Intel Stratix 10 MX FPGA and be connected back to back.

### Dependencies

Both the DUT and Packet Generator machines should be able to run Ensō. Refer to [Ensō's Setup](https://crossroadsfpga.github.io/enso/getting_started/) for the system requirements and dependencies. If the DUT and the Packet Generator machines are running Ubuntu, the `experiment.py` script will attempt to automatically install the dependencies for you.

In addition, the client machine should have `python3.9` or later installed as well as `rsync` and `ssh`. These are **not** automatically installed by the experiment script.

If Python3.9 or later is not available in your distribution, you may install the latest python through [homebrew](https://brew.sh/) or [pyenv](https://github.com/pyenv/pyenv).

### SSH Connectivity

You should be able to access both the DUT and the Packet Generator machines from the Client machine using key-based SSH with a **passwordless key**. The experiment script does not support SSH Agent so you must make sure that you specify the `IdentityFile` in the `~/.ssh/config` file in the client machine. For example:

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

You will use the host name defined in the `~/.ssh/config` file to specify the DUT and Packet Generator machines in the experiment configuration (In the example above that would be `host_a` and `host_b`).

### Setup

Once you have all the required client dependencies and SSH connectivity setup to all machines, you are ready to setup the experiment environment. Start by cloning this repository in the **client** machine, if you haven't already:

```bash
git clone https://github.com/crossroadsfpga/enso_eval
cd enso_eval
```

With the repository cloned, you can automatically setup the experiment environment by running the `setup.sh` script in the client machine. The script can take as argument either a path to the bitstream to be used in the experiments[^1] or `--download` to automatically download the appropriate bitstream from Ensō's git repository. For example:

```bash
./setup.sh --download
```

[^1]: Refer to the [Ensō documentation](https://crossroadsfpga.github.io/enso/compiling_hardware/) for more information on how to synthesize the bitstream.

The script will also automatically clone the Ensō repository, install some python dependencies needed in the client machine and pre-populate the `experiment_config.toml` configuration file.

After running the script you should edit the generated `experiment_config.toml` file to specify the host names of the DUT and Packet Generator machines as well as other details about the environment such as PCIe addresses and FPGA IDs. Refer to the comments on the configuration file itself for more details about each option that you need to configure.

Once you are done setting all the options in the configuration file, you can use the `experiment.py` script to run the experiments. Since running the complete set of automated experiments may take a long time (~20h), we recommend that you run the `experiment.py` script with the `--setup-only` option to skip the experiments and make sure that everything is setup correctly. For example:

```bash
python3 experiment.py . --setup-only
```

### Helper environment variables

To avoid having to specify command line arguments for parameters that you already defined in the `experiment_config.toml` file, you can use the `set_constants.py` script to define helper environment variables based on the configuration file. We will use these variables in the next steps.

To define the helper variables in your shell, run the command bellow in the **client** machine:

```bash
source <(python3 set_constants.py)
```

### Running a simple echo experiment

To get things started, we will show how to manually run an echo server on the DUT machine and feed it with packets generated using EnsōGen on the Packet Generator machine. This serves two purposes. The first it to get you familiar with how to run an application with Ensō. The second is to verify the main claim that Ensō can sustain full 100&thinsp;Gbps line rate (148.8&thinsp;Mpps) using a single core.

#### Loading the bitstream

Start by using the newly installed `enso` command to load the bitstream and configure the Ensō NICs on both the DUT and Packet Generator machines. From the **client machine**, run:

```bash
enso $PKTGEN_ENSO_PATH --host $PKTGEN_HOSTNAME --fpga $PKTGEN_ENSO_FPGA_ID --fallback-queues 4 --enable-rr

enso $DUT_ENSO_PATH --host $DUT_HOSTNAME --fpga $ENSO_DUT_FPGA_ID
```

You may run both commands at the same time in different terminal windows. Make sure to define the [helper environment variables](#helper-environment-variables) in each terminal window that you open by running `source <(python3 set_constants.py)`.

Below is an explanation of the options used.

To setup the Packet Generator machine's Ensō NIC:

- `$PKTGEN_ENSO_PATH`: This is the path to the Ensō repository on the Packet Generator machine.
- `--host $PKTGEN_HOSTNAME`: This specifies the host name of the Packet Generator machine as defined in the `~/.ssh/config` file (e.g., `host_a` or `host_b` in the [example above](#ssh-connectivity)).
- `--fpga $PKTGEN_ENSO_FPGA_ID`: This specifies the FPGA ID to use on the Packet Generator machine.
- `--fallback-queues 4`: This specifies the number of fallback queues to use to receive packets back in EnsōGen. Fallback queues are used to send packets that do not match any rule in the Ensō NIC's flow table. Using fallback queues ensure that EnsōGen will receive any packet that arrives at the host's Ensō NIC.
- `--enable-rr`: Fallback queues work using RSS by default. This option enables round-robin scheduling of fallback queues, which ensures that EnsōGen will receive back an even distribution of packets among its pipes, regardless of the workload.

To setup the DUT machine's Ensō NIC:
- `$DUT_ENSO_PATH`: This is the path to the Ensō repository on the DUT machine.
- `--host $DUT_HOSTNAME`: This specifies the host name of the DUT machine as defined in the `~/.ssh/config` file (e.g., `host_a` or `host_b` in the [example above](#ssh-connectivity)).
- `--fpga $ENSO_DUT_FPGA_ID`: This specifies the FPGA ID to use on the DUT machine.

After the commands finish running, you will be presented with a JTAG console for both FPGAs. You can leave the consoles open as we will use them to check NIC statistics later.

Before moving on, check if the FPGAs are listed as PCIe devices. You can do so by running `enso/scripts/list_enso_nics.sh` on both machines. If an FPGA is listed as a USB device but not as a PCIe device, you should reboot the machine and run the above command again for the corresponding machine.[^2]

[^2]: Rebooting should only be required the first time you load the FPGA after the server has been power cycled. Note that this is not the same as rebooting the machine.

#### Running the echo server and EnsōGen

Now that both FPGAs are loaded and configured, you should run the echo server. To do so, run the following commands:

```bash
# SSH to the DUT machine and bring the helper environment variables along.
ssh -t $DUT_HOSTNAME "$(python3 set_constants.py); exec \$SHELL -l"

# Run the echo server.
cd $DUT_ENSO_PATH
sudo ./build/software/examples/echo 1 2 0
```

This will run the echo server with one CPU core, two pipes and will not busy loop for each packet. You can later try changing the number of CPU cores, pipes per core, and cycles per packet to see how it affects performance (remember to also change EnsōGen's input pcap accordingly).

After the echo server is running, you can run EnsōGen to send packets. You can specify any pcap file as input to EnsōGen. For convenience, we provide some sample pcaps that you can use in `enso/scripts/sample_pcaps`. These pcaps are composed of packets with the destination IP and port that match the echo server's default bind.

Start by sending 1000 packets:

```bash
# SSH to the pktgen machine and bring the helper environment variables along.
ssh -t $PKTGEN_HOSTNAME "$(python3 set_constants.py); exec \$SHELL -l"

# Run EnsōGen.
cd $PKTGEN_ENSO_PATH
sudo ./scripts/ensogen.sh ./scripts/sample_pcaps/2_64_1_2.pcap 100 --pcie-addr $PKTGEN_PCIE_ADDR_ENSO --multicore --count 1000
```

Note that `100` is the sending rate in Gbps and `--pcie-addr $PKTGEN_PCIE_ADDR_ENSO` specifies the PCIe address of the Ensō NIC that we will use with EnsōGen. The `--multicore` option tells EnsōGen to use separate cores for sending and receiving packets and the `--count` option specifies the number of packets to send.

The pcap file name follows the format `<number of destinations>_<packet size>_<number of sources>_<number of packets>.pcap`. 64B is the minimum packet size and here we use a pcap with two destinations so that we can send packets to both pipes. EnsōGen will send the same pcap file repeatedly until the target number of packets is reached.

After running the command above, you should see the echo server forwarding 1000 packets and EnsōGen receiving them back. You can check the statistics on the JTAG console for both machines to see how the NIC counters have changed. Simply type the following command on each JTAG console to see the statistics:

```tcl
get_top_stats
```

You should pay attention to the first two counters: `IN_PKT` and `OUT_PKT`. These show the number of packets that entered the NIC (RX) and left the NIC (TX). You may refer to the [Hardware Counter docs](https://crossroadsfpga.github.io/enso/hardware/counters/) for a description of each counter.

You can also have EnsōGen send an unlimited number of packets by suppressing the `--count` option. This will send packets until you press `Ctrl+C` on the EnsōGen terminal. Let's use this to verify the throughput of the echo server:

```bash
ssh -t $PKTGEN_HOSTNAME "$(python3 set_constants.py); exec \$SHELL -l"

cd $PKTGEN_ENSO_PATH
sudo ./scripts/ensogen.sh ./scripts/sample_pcaps/2_64_1_2.pcap 100 --pcie-addr $PKTGEN_PCIE_ADDR_ENSO --multicore
```

If your CPU is powerful enough, you should see that the echo server is sending and receiving packets at full 100&thinsp;Gbps line rate (148.8&thinsp;Mpps) while using a single core! (You may run `htop` on the DUT machine to check the CPU utilization.)

You may now stop EnsōGen by pressing `Ctrl+C`. After EnsōGen stops, you can stop the echo server also by pressing `Ctrl+C`. The same is true for the two JTAG consoles.

## Detailed Instructions

We now describe how to reproduce the main claims in the paper.



 You will be using the `experiment.py` script to automatically run the experiments.

Assuming that you have followed the previous instructions to configure [SSH connectivity](#ssh-connectivity) and to [setup the environment](#setup), you should now be able to use the `experiment.py` script to run the experiments automatically.

The `experiment.py` script will automatically copy the repository to the DUT and Packet Generator machines, run the setup on these machines, and run the experiments. It is also able to automatically restart from where it left off in case it is interrupted.

Since many of the experiments measure zero-loss throughput (RFC 2544 methodology) every data point requires a binary search to find the maximum throughput without loss. This adds a significant amount of time to the experiments.

### Profiling Ensō

<!-- To run the experiments with Ensō, make sure that the testbed is set to [configuration 1](#configurations) (Stratix 10 to Stratix 10) and that the `experiment_config.toml` file reflects your environment.  -->

Then, run the `experiment.py` script without any options. You should specify a path in the client machine to save the results from the experiments. For instance, you may run:

```bash
python3 experiment.py ~/data
```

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

## Claims

Here is the summary of each claim, their associated figure in the paper, and the experiment name in `experiment.py`.

| Claim | Figure    | Experiment names in `experiment.py` |
| ----- | --------- | ---------------------- |
| **#1** Ensō can reach full 100&thinsp;Gbps line rate (148.8&thinsp;Mpps) with a single core. | Figure 8  | - `"Ensō throughput vs. cores"` |
| **#2** Reactive notifications allow Ensō to reach 100&thinsp;Gbps but increase latency. | Figure 10 | - `"Ensō RTT vs. load"`<br/>- `"Ensō (desc per pkt) RTT vs. load"` |
| **#3** Ensō's notification prefetching keeps the high-throughput benefits of reactive notifications while reducing the latency impact. | Figure 11 | - `"Ensō RTT vs. load"`<br/>- `"Ensō (prefetching) RTT vs. load"` |
| **#4** Ensō scales to more than 1000 pipes with 4 cores but throughput drops with a single core when using more than 32 pipes with the most pessimistic workload. | Figure 12 | - `"Ensō throughput vs. ensō pipes"`<br/>- `"Ensō throughput vs. ensō pipes (2 cores)"`<br/>- `"Ensō throughput vs. ensō pipes (4 cores)"`<br/>- `"Ensō throughput vs. ensō pipes (8 cores)"`|
| **#5** Ensō can achieve 100&thinsp;Gbps throughput regardless of number of cores and packet sizes. | Figure 13 | - `"Ensō throughput vs. packet size"` |
| **#6** Our implementation of [Google's Maglev load balancer](https://www.usenix.org/conference/nsdi16/technical-sessions/presentation/eisenbud) reaches 148.8&thinsp;Mpps with two cores for the cached and the SYN-Flood workload. | Figure 14 | - `"Ensō Maglev throughput (SYN flood)"`<br/>- `"Ensō Maglev throughput (Cached)"` |
