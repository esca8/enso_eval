#!/usr/bin/env python3

import itertools
import sys
import time

from collections import defaultdict
from pathlib import Path
from typing import Any, Optional, TextIO, Union

import click
import paramiko

from rich.console import Group
from rich.live import Live
from rich.progress import (
    BarColumn,
    Progress,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)

from netexp.helpers import (
    get_ssh_client,
    remote_command,
    watch_command,
    set_remote_host_clock,
    download_file,
)
from netexp.pktgen.dpdk import DpdkConfig
from netexp.throughput import zero_loss_throughput

from norman.norman_pktgen import NormanPktgen
from norman.norman_dataplane import NormanDataplane

if sys.version_info < (3, 9, 0):
    raise Exception("Python 3.9 or a more recent version is required.")

PKTGEN_HOSTNAME = "mxhost"
DUT_HOSTNAME = "scotchbuild"

NORMAN_PATH = "/home/sadok/norman"
NORMAN_EVAL_PATH = "/home/sadok/norman_eval"

# RUN_NORMAN_ECHO_CMD = f'sudo {NORMAN_PATH}/software/build/echo_event'
RUN_NORMAN_ECHO_CMD = f"sudo {NORMAN_PATH}/software/build/examples/echo"
RUN_NORMAN_MANY_DSC_QUEUES_ECHO_CMD = RUN_NORMAN_ECHO_CMD
RUN_DPDK_ECHO_CMD = f"sudo {NORMAN_EVAL_PATH}/NormanBaseline/build/bin/server"
RUN_SETUP_CMD = f"sudo {NORMAN_EVAL_PATH}/setup.sh"

PCIE_BW_OUT_FILE = "/home/sadok/pcie_out.csv"
PCIE_BW_COMMAND = f"sudo pcm-iio 1.0 -csv={PCIE_BW_OUT_FILE}"

L1D_MISS_COMMAND = ""
L1D_MISS_OUT_FILE = ""

MAGLEV_PATH = f"{NORMAN_EVAL_PATH}/maglev/build_release/bin"
NORMAN_MAGLEV_CMD = f"sudo {MAGLEV_PATH}/norman_maglev"
DPDK_MAGLEV_CMD = f"sudo {MAGLEV_PATH}/dpdk_maglev"

TOOLS_PATH = f"{NORMAN_EVAL_PATH}/tools"
CHANGE_DDIO_CMD = f"sudo {TOOLS_PATH}/ddio-bench/change-ddio"

NORMAN_DUT_PCIE_ADDR = "65:00.0"
NORMAN_DUT_FPGA_ID = "1-12"

DPDK_MEM_CHANNELS = 4
DPDK_DUT_PCIE_ADDR = "17:00.1"

# We use Norman Pktgen (at PKTGEN_HOSTNAME) to test both Norman and DPDK.
PKTGEN_PCIE_ADDR_NORMAN = "0000:65:00.0"  # Pktgen used to test Norman.
# PKTGEN_PCIE_ADDR_DPDK = "0000:17:00.0"  # Pktgen used to test DPDK.
PKTGEN_PCIE_ADDR_DPDK = "0000:65:00.0"  # Using same FPGA for both experiments.

PKTGEN_NORMAN_FPGA_ID = "1-12"
# PKTGEN_DPDK_FPGA_ID = "1-13"
PKTGEN_DPDK_FPGA_ID = "1-12"  # Using same FPGA for both experiments.

DEFAULT_NB_LLC_WAYS = 11  # Skylake.
DEFAULT_NB_DDIO_WAYS = 2

DUT_LOG_FILE = "dut.log"
PKTGEN_LOG_FILE = "pktgen.log"


def set_remote_ddio_ways(
    ssh_client: paramiko.SSHClient,
    device_bus: str,
    nb_ways: int,
    total_nb_ways: int,
    log_file: Union[bool, TextIO] = False,
) -> None:
    """Set the number of ways for the DDIO on a remote host.

    Args:
        ssh_client: SSH connection to the remote host.
        device_bus: PCI bus of the device (in hex).
        nb_ways: The number of DDIO ways to set (set to 0 to disable DDIO).
        total_nb_ways: The total number of DDIO ways on the remote host.
    """
    assert 0 <= nb_ways <= total_nb_ways

    enable_ddio = int(nb_ways > 0)
    device_bus = device_bus.split("0x")[-1]

    cmd = remote_command(
        ssh_client,
        f"{CHANGE_DDIO_CMD} 0x{device_bus} {enable_ddio}",
        print_command=True,
    )
    watch_command(cmd, stdout=log_file, stderr=log_file)
    status = cmd.recv_exit_status()
    if status != 0:
        raise RuntimeError(f'Could not change DDIO for bus "{device_bus}"')

    if nb_ways == 0:
        return

    if nb_ways > total_nb_ways:
        raise ValueError(
            f"Cannot set number of ways to {nb_ways}, only "
            f"{total_nb_ways} available"
        )

    full_mask = (1 << total_nb_ways) - 1
    ddio_mask = (full_mask << (total_nb_ways - nb_ways)) & full_mask
    cmd = remote_command(ssh_client, f"sudo wrmsr 0xc8b {hex(ddio_mask)}")
    watch_command(cmd, stdout=log_file, stderr=log_file)
    status = cmd.recv_exit_status()
    if status != 0:
        raise RuntimeError(
            f"Could not change the number of DDIO ways to {nb_ways}"
        )
    return


class Dut:
    def __init__(self, log_file: Union[bool, TextIO] = False) -> None:
        self.log_file = log_file

    def start(self) -> None:
        raise NotImplementedError

    def restart(self) -> None:
        raise NotImplementedError

    def wait_ready(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def wait_stop(self) -> None:
        raise NotImplementedError

    def zero_loss_throughput(
        self,
        pktgen: NormanPktgen,
        pkt_size: int,
        max_throughput: int = 100_000_000_000,
        precision: int = 100_000_000,
    ) -> int:
        self.wait_ready()
        throughput = zero_loss_throughput(
            pktgen,
            pkt_size,
            max_throughput=max_throughput,
            precision=precision,
        )
        return throughput


class MultiCoreDut(Dut):
    def __init__(
        self,
        cpu_clock: int,
        pcie_device_addr: str,
        nb_llc_ways: int = DEFAULT_NB_LLC_WAYS,
        nb_ddio_ways: int = DEFAULT_NB_DDIO_WAYS,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)

        self.core_clocks = {}
        self.last_ddio_setting = {}
        self.cpu_clock = (cpu_clock,)
        self.pcie_device_addr = pcie_device_addr
        self.nb_llc_ways = nb_llc_ways
        self.nb_ddio_ways = nb_ddio_ways

    def start(
        self, nb_cores: int, queues_per_core: int = 1, nb_cycles: int = 0
    ) -> None:
        raise NotImplementedError

    def set_cpu_clock(self, clk_frequency: int) -> None:
        self.cpu_clock = clk_frequency

    def set_ddio_ways(self, nb_ways: int) -> None:
        self.nb_ddio_ways = nb_ways
        self.apply_ddio_ways()

    def get_ssh_client(self) -> paramiko.SSHClient:
        raise NotImplementedError

    def get_hostname(self) -> str:
        raise NotImplementedError

    def apply_clock_to_cores(self, nb_cores: int) -> None:
        wait_for_clock = False

        for i in range(nb_cores):
            if self.core_clocks.get(i, None) != self.cpu_clock:
                set_remote_host_clock(
                    self.get_ssh_client(), self.cpu_clock, [i]
                )
                self.core_clocks[i] = self.cpu_clock
                wait_for_clock = True

        # HACK(sadok): For some unknown reason running a command right after
        # setting the clock leads to a slight a performance degradation.
        if wait_for_clock:
            time.sleep(5)

    def apply_ddio_ways(self) -> None:
        # This should work for 0000:17:00.0 and 17:00.0 formats.
        device_bus = self.pcie_device_addr.split(":")[-2]

        if self.last_ddio_setting.get(device_bus, None) == self.nb_ddio_ways:
            return

        set_remote_ddio_ways(
            self.get_ssh_client(),
            device_bus,
            self.nb_ddio_ways,
            self.nb_llc_ways,
            self.log_file,
        )
        self.last_ddio_setting[device_bus] = self.nb_ddio_ways


class NopDut(MultiCoreDut):
    def start(self, nb_cores: int, queues_per_core: int = 1) -> None:
        pass

    def restart(self) -> None:
        pass

    def wait_ready(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def wait_stop(self) -> None:
        pass

    def set_cpu_clock(self, clk_frequency) -> None:
        pass


class NormanEchoDut(MultiCoreDut):
    def __init__(
        self,
        dataplane: NormanDataplane,
        pcie_device_addr: str,
        desc_per_pkt: bool = False,
        cpu_clock: int = 0,
        port: int = 80,
        many_dsc_queues: bool = False,
        verbose: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(cpu_clock, pcie_device_addr, **kwargs)

        self.dataplane = dataplane
        self.desc_per_pkt = desc_per_pkt
        self.port = port
        self.many_dsc_queues = many_dsc_queues
        self.verbose = verbose

        self.sw_instances = []
        self.running = False

    def start(
        self, nb_cores: int, queues_per_core: int = 4, nb_cycles: int = 0
    ) -> None:
        if self.running:
            raise RuntimeError("Program already running")

        if self.desc_per_pkt:
            self.dataplane.enable_desc_per_pkt()

        if self.many_dsc_queues:
            cmd = RUN_NORMAN_MANY_DSC_QUEUES_ECHO_CMD
        else:
            cmd = RUN_NORMAN_ECHO_CMD

        self.apply_clock_to_cores(nb_cores)
        self.apply_ddio_ways()

        for i in range(nb_cores):
            sw = remote_command(
                self.dataplane.ssh_client,
                f"{cmd} {i} {self.port} {queues_per_core} {nb_cycles}",
                pty=True,
                print_command=True,
            )
            self.sw_instances.append(sw)

        self.running_nb_cores = nb_cores
        self.running_queues_per_core = queues_per_core
        self.running_nb_cycles = nb_cycles
        self.running = True

    def restart(self) -> None:
        if not self.running:
            raise RuntimeError("DUT not running")
        self.stop()
        self.wait_stop()
        self.start(
            self.running_nb_cores,
            self.running_queues_per_core,
            self.running_nb_cycles,
        )
        self.wait_ready()

    def wait_ready(self) -> None:
        if not self.running:
            raise RuntimeError("Program did not start")

        for sw_inst in self.sw_instances:
            watch_command(
                sw_inst,
                keyboard_int=self.stop,
                stdout=self.log_file,
                stderr=self.log_file,
                stop_pattern="Starting...",
            )

            # If a sw instance already finished, something wrong happened.
            if sw_inst.exit_status_ready():
                raise RuntimeError("Program terminated before experiment")

    def stop(self) -> None:
        if not self.running:
            return

        for sw_inst in self.sw_instances:
            sw_inst.send(b"\x03")  # Ctrl+C.

        for sw_inst in self.sw_instances:
            watch_command(sw_inst, stdout=self.log_file, stderr=self.log_file)

        # Set clocks back to maximum.
        set_remote_host_clock(
            self.dataplane.ssh_client, 0, list(range(self.running_nb_cores))
        )

        if self.desc_per_pkt:
            self.dataplane.disable_desc_per_pkt()

        self.sw_instances = []

        self.running = False

    def wait_stop(self) -> None:
        pass

    def get_ssh_client(self) -> paramiko.SSHClient:
        return self.dataplane.ssh_client

    def get_hostname(self) -> str:
        return self.dataplane.host


class NormanMaglevDut(NormanEchoDut):
    def __init__(
        self,
        dataplane: NormanDataplane,
        pcie_device_addr: str,
        nb_backends: int,
        **kwargs: Any,
    ) -> None:
        super().__init__(dataplane, pcie_device_addr, **kwargs)

        self.nb_backends = nb_backends

        self.core_clocks = {}
        self.sw_instances = []
        self.running = False

    def start(
        self, nb_cores: int, queues_per_core: int = 4, nb_cycles: int = 0
    ) -> None:
        if self.running:
            raise RuntimeError("Program already running")

        # Maglev relies on hashing flows to cores.
        self.dataplane.fallback_queues = queues_per_core * nb_cores

        self.apply_clock_to_cores(nb_cores)

        # We need proc-type=auto here so that we can start multiple DPDK
        # processes.
        for i in range(nb_cores):
            sw = remote_command(
                self.dataplane.ssh_client,
                f"{NORMAN_MAGLEV_CMD} -l {i} --proc-type=auto -- "
                f"{i} {queues_per_core} {self.nb_backends}",
                pty=True,
                print_command=True,
            )
            self.sw_instances.append(sw)

        self.running_nb_cores = nb_cores
        self.running_queues_per_core = queues_per_core
        self.running = True

    def stop(self) -> None:
        if not self.running:
            return

        for sw_inst in self.sw_instances:
            sw_inst.send(b"\x03")  # Ctrl+C.

        for sw_inst in self.sw_instances:
            watch_command(sw_inst, stdout=self.verbose, stderr=self.verbose)

        # Set clocks back to maximum.
        set_remote_host_clock(
            self.dataplane.ssh_client, 0, list(range(self.running_nb_cores))
        )

        self.sw_instances = []

        self.running = False


class DpdkEchoDut(MultiCoreDut):
    def __init__(
        self,
        hostname: str,
        pcie_device_addr: str,
        cpu_clock: int = 0,
        verbose: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(cpu_clock, pcie_device_addr, **kwargs)

        self.hostname = hostname
        self.verbose = verbose
        self.core_clocks = {}
        self.ssh_client = None

        self.running = False

    def set_cpu_clock(self, cpu_clock: int) -> None:
        self.cpu_clock = cpu_clock

    def start(
        self, nb_cores: int, queues_per_core: int = 1, nb_cycles: int = 0
    ) -> None:
        if self.running:
            raise RuntimeError("Program already running")

        self.running_cores = list(range(nb_cores))

        dpdk_config = DpdkConfig(
            cores=self.running_cores,
            mem_channels=DPDK_MEM_CHANNELS,
            pci_allow_list=DPDK_DUT_PCIE_ADDR,
        )

        ssh_client = self.get_ssh_client()

        self.apply_clock_to_cores(nb_cores)

        self.sw_instance = remote_command(
            ssh_client,
            f"{RUN_DPDK_ECHO_CMD} {dpdk_config} -- "
            f"--q-per-core {queues_per_core} --nb-cycles {nb_cycles}",
            pty=True,
            print_command=True,
        )

        self.running = True
        self.running_nb_cores = nb_cores
        self.running_queues_per_core = queues_per_core
        self.nb_cycles = nb_cycles

    def restart(self) -> None:
        if not self.running:
            raise RuntimeError("DUT not running")
        self.stop()
        self.wait_stop()
        self.start(
            self.running_nb_cores, self.running_queues_per_core, self.nb_cycles
        )
        self.wait_ready()

    def wait_ready(self) -> None:
        if not self.running:
            raise RuntimeError("Program did not start")

        watch_command(
            self.sw_instance,
            keyboard_int=self.stop,
            stop_pattern="Starting core 0 with first queue 0",
            stdout=self.log_file,
            stderr=self.log_file,
        )

        # If the sw instance already finished, something wrong happened.
        if self.sw_instance.exit_status_ready():
            raise RuntimeError("Program terminated before experiment")

    def stop(self) -> None:
        if not self.running:
            return

        self.sw_instance.send(b"\x03")  # Ctrl+C.
        watch_command(
            self.sw_instance, stdout=self.log_file, stderr=self.log_file
        )

        ssh_client = self.get_ssh_client()

        # Set clocks back to maximum.
        set_remote_host_clock(ssh_client, 0, self.running_cores)

        self.close_ssh_client()

        self.running = False

    def wait_stop(self) -> None:
        pass

    def get_ssh_client(self) -> paramiko.SSHClient:
        if self.ssh_client is None:
            self.ssh_client = get_ssh_client(self.hostname)
        return self.ssh_client

    def close_ssh_client(self) -> None:
        if self.ssh_client is None:
            return
        self.ssh_client.close()
        del self.ssh_client
        self.ssh_client = None

    def get_hostname(self) -> str:
        return self.hostname


class DpdkMaglevDut(DpdkEchoDut):
    def __init__(
        self,
        hostname: str,
        pcie_device_addr: str,
        nb_backends: int,
        **kwargs: Any,
    ) -> None:
        super().__init__(hostname, pcie_device_addr, **kwargs)
        self.nb_backends = nb_backends

    def start(
        self, nb_cores: int, queues_per_core: int = 1, nb_cycles: int = 0
    ) -> None:
        if self.running:
            raise RuntimeError("Program already running")

        self.running_cores = list(range(nb_cores))

        dpdk_config = DpdkConfig(
            cores=self.running_cores,
            mem_channels=DPDK_MEM_CHANNELS,
            pci_allow_list=DPDK_DUT_PCIE_ADDR,
        )

        ssh_client = self.get_ssh_client()

        self.apply_clock_to_cores(nb_cores)

        self.sw_instance = remote_command(
            ssh_client,
            f"{DPDK_MAGLEV_CMD} {dpdk_config} -- "
            f"--q-per-core {queues_per_core} --nb-backends {self.nb_backends}",
            pty=True,
            print_command=True,
        )

        self.running = True
        self.running_nb_cores = nb_cores
        self.running_queues_per_core = queues_per_core


class Experiment:
    def __init__(self, name: str, iterations: int) -> None:
        self.name = name
        self.iterations = iterations

    def run(self, step_progress: Progress, current_iter: int) -> None:
        raise NotImplementedError

    def run_many(self, progress: Progress, step_progress: Progress) -> None:
        task_id = progress.add_task("", total=self.iterations, name=self.name)
        for iter in range(self.iterations):
            self.run(step_progress, iter)
            progress.update(task_id, advance=1)

        progress.update(task_id, description="[bold green] done!")


class ThroughputExperiment(Experiment):
    def __init__(
        self,
        name: str,
        iterations: int,
        save_name: Path,
        dut: MultiCoreDut,
        pktgen: NormanPktgen,
        pkt_sizes: list[int],
        nb_cores: list[int],
        queues_per_core: list[int],
        cpu_clocks: list[int],
        nb_cycles: list[int],
        ddio_ways: list[int],
        precision: int = 100_000_000,
        pktgen_args: Optional[dict[str, int]] = None,
    ) -> None:
        super().__init__(name, iterations)
        self.save_name = save_name
        self.pktgen = pktgen
        self.pkt_sizes = pkt_sizes
        self.nb_cores = nb_cores
        self.queues_per_core = queues_per_core
        self.cpu_clocks = cpu_clocks
        self.nb_cycles = nb_cycles
        self.ddio_ways = ddio_ways
        self.precision = precision
        self.pktgen_args = pktgen_args or {}
        self.dut = dut

        header = (
            "pkt_size,nb_cores,queues_per_core,cpu_clock,nb_cycles,ddio_ways,"
            "precision,throughput\n"
        )

        self.experiment_tracker = defaultdict(int)

        # If file exists, continue where we left.
        if self.save_name.exists():
            print(self.save_name)
            with open(self.save_name) as f:
                read_header = f.readline()
                assert header == read_header
                for row in f.readlines():
                    end = row.rfind(",")
                    self.experiment_tracker[row[:end]] += 1
        else:
            with open(self.save_name, "w") as f:
                f.write(header)

    def run(self, step_progress: Progress, current_iter: int) -> None:
        experiments = list(
            itertools.product(
                self.pkt_sizes,
                self.nb_cores,
                self.queues_per_core,
                self.cpu_clocks,
                self.nb_cycles,
                self.ddio_ways,
            )
        )

        task_id = step_progress.add_task(self.name, total=len(experiments))

        for (
            pkt_size,
            cores,
            q_per_core,
            cpu_clock,
            cycles,
            ddio_way,
        ) in experiments:
            exp_str = (
                f"{pkt_size},{cores},{q_per_core},{cpu_clock},{cycles},"
                f"{ddio_way}"
            )

            exp_str_with_precision = f"{exp_str},{self.precision}"

            if self.experiment_tracker[exp_str_with_precision] > current_iter:
                print(f"Skipping: {exp_str_with_precision}")
                step_progress.update(task_id, advance=1)
                continue

            step_progress.update(task_id, description=f"({exp_str})")

            if "pcap" in self.pktgen_args:
                raise NotImplementedError
            else:
                pkt_size = self.pktgen_args.get("pkt_size", pkt_size)
                nb_src = self.pktgen_args.get("nb_src", 1)
                nb_dst = self.pktgen_args.get("nb_dst", q_per_core * cores)
                self.pktgen.set_params(pkt_size, nb_src, nb_dst)

            self.dut.set_cpu_clock(cpu_clock)
            self.dut.set_ddio_ways(ddio_way)
            self.dut.start(cores, q_per_core, cycles)

            throughput = self.dut.zero_loss_throughput(
                self.pktgen, pkt_size, precision=self.precision
            )

            self.dut.stop()
            self.dut.wait_stop()

            with open(self.save_name, "a") as f:
                f.write(f"{exp_str_with_precision},{throughput}\n")

            step_progress.update(task_id, advance=1)

        step_progress.update(task_id, visible=False)


class LatencyExperiment(Experiment):
    def __init__(
        self,
        name: str,
        iterations: int,
        base_save_name: Path,
        dut: MultiCoreDut,
        pktgen: NormanPktgen,
        pkt_sizes: list[int],
        nb_cores: list[int],
        queues_per_core: list[int],
        cpu_clocks: list[int],
        throughput_loads: list[int],
        target_duration: int = 5,
        always_save: bool = False,
        pktgen_args: Optional[dict[str, int]] = None,
    ) -> None:
        super().__init__(name, iterations)
        self.base_save_name = base_save_name
        self.pktgen = pktgen
        self.pkt_sizes = pkt_sizes
        self.nb_cores = nb_cores
        self.queues_per_core = queues_per_core
        self.cpu_clocks = cpu_clocks
        self.pktgen_args = pktgen_args or {}
        self.throughput_loads = throughput_loads
        self.throughput_loads.sort()
        self.target_duration = target_duration
        self.dut = dut
        self.iter_nb = 0
        self.always_save = always_save

        throughput_header = (
            "pkt_size,nb_cores,queues_per_core,cpu_clock,load,throughput\n"
        )

        if not self.base_save_name.exists():
            with open(self.base_save_name, "w") as f:
                f.write(throughput_header)

    def _get_save_file_name(
        self,
        pkt_size: int,
        cores: int,
        q_per_core: int,
        cpu_clock: int,
        load: int,
    ):
        stem = self.base_save_name.stem
        stem = f"{stem}-{pkt_size}_{cores}_{q_per_core}_{cpu_clock}_{load}"
        save_name = self.base_save_name.with_stem(stem)

        return save_name

    def run(self, step_progress: Progress, current_iter: int) -> None:
        experiments = list(
            itertools.product(
                self.pkt_sizes,
                self.nb_cores,
                self.queues_per_core,
                self.cpu_clocks,
            )
        )

        task_total = len(experiments) * len(self.throughput_loads)
        task_id = step_progress.add_task(self.name, total=task_total)

        for (pkt_size, cores, q_per_core, cpu_clock) in experiments:
            for i, load in enumerate(self.throughput_loads):
                save_file_name = self._get_save_file_name(
                    pkt_size, cores, q_per_core, cpu_clock, load
                )

                exp_str = f"{pkt_size},{cores},{q_per_core},{cpu_clock},{load}"

                if save_file_name.exists():
                    print(f"Skipping: {save_file_name}")
                    step_progress.update(task_id, advance=1)
                    continue

                step_progress.update(task_id, description=f"({exp_str})")

                if "pcap" in self.pktgen_args:
                    raise NotImplementedError
                else:
                    pkt_size = self.pktgen_args.get("pkt_size", pkt_size)
                    nb_src = self.pktgen_args.get("nb_src", 1)
                    nb_dst = self.pktgen_args.get("nb_dst", q_per_core * cores)
                    self.pktgen.set_params(pkt_size, nb_src, nb_dst)

                self.dut.set_cpu_clock(cpu_clock)
                self.dut.start(cores, q_per_core)
                self.dut.wait_ready()

                pps = load / ((pkt_size + 20) * 8)
                nb_pkts = int(pps * self.target_duration)

                # Make sure RTT hist is enabled.
                og_rtt_hist = self.pktgen.rtt_hist
                # og_stats_delay = self.pktgen.stats_delay
                self.pktgen.rtt_hist = True

                # Get 10 stats samples.
                # self.pktgen.stats_delay = self.target_duration * 1000 // 10

                self.pktgen.clean_stats()

                self.pktgen.start(load, nb_pkts)

                save_file = True

                try:
                    self.pktgen.wait_transmission_done()
                except RuntimeError as e:
                    # HACK(sadok): Should use proper Exception class.
                    if e.args[0] != "Error running Norman Pktgen":
                        raise
                    save_file = False or self.always_save

                nb_rx_pkts = self.pktgen.get_nb_rx_pkts()

                self.dut.stop()

                # Restore previous configuration.
                self.pktgen.rtt_hist = og_rtt_hist
                # self.pktgen.stats_delay = og_stats_delay

                # Do not save if error occurred in Norman pktgen. This includes
                # not receiving all packets back, which indicates that the DUT
                # cannot keep up with the offered load.
                if save_file:
                    print("nb_rx_pkts: ", nb_rx_pkts)
                    print("nb_pkts: ", nb_pkts)

                    if nb_rx_pkts > nb_pkts:
                        raise RuntimeError(
                            "Received more packets than sent. "
                            "Measurement is unreliable."
                        )

                    print(
                        f"Downloading file {self.pktgen.hist_file} to "
                        f"{save_file_name}"
                    )
                    download_file(
                        self.pktgen.dataplane.host,
                        self.pktgen.hist_file,
                        save_file_name,
                    )
                else:
                    steps = len(self.throughput_loads) - i
                    step_progress.update(task_id, advance=steps)
                    break

                with open(self.base_save_name, "a") as f:
                    f.write(f"{exp_str},{self.pktgen.get_rx_throughput()}\n")

                step_progress.update(task_id, advance=1)

        step_progress.update(task_id, visible=False)


class MeasureDutExperiment(Experiment):
    def __init__(
        self,
        name: str,
        iterations: int,
        base_save_name: Path,
        dut: MultiCoreDut,
        pktgen: NormanPktgen,
        pkt_sizes: list[int],
        nb_cores: list[int],
        queues_per_core: list[int],
        cpu_clocks: list[int],
        loads: list[int],
        target_duration: int = 20,
        pktgen_args: Optional[dict[str, int]] = None,
        verbose: bool = False,
    ) -> None:
        super().__init__(name, iterations)
        self.base_save_name = base_save_name
        self.pktgen = pktgen
        self.pkt_sizes = pkt_sizes
        self.nb_cores = nb_cores
        self.queues_per_core = queues_per_core
        self.cpu_clocks = cpu_clocks
        self.loads = loads
        self.target_duration = target_duration
        self.verbose = verbose
        self.pktgen_args = pktgen_args or {}
        self.dut = dut

        if not self.base_save_name.exists():
            with open(self.base_save_name, "w") as f:
                f.write(
                    "pkt_size,nb_cores,queues_per_core,cpu_clock,load,"
                    "throughput\n"
                )

        assert target_duration > 5

    def _get_save_file_name(
        self,
        pkt_size: int,
        cores: int,
        q_per_core: int,
        cpu_clock: int,
        load: int,
    ):
        stem = self.base_save_name.stem
        stem = f"{stem}-{pkt_size}_{cores}_{q_per_core}_{cpu_clock}_{load}"
        save_name = self.base_save_name.with_stem(stem)

        return save_name

    def run(self, step_progress: Progress, current_iter: int) -> None:
        experiments = list(
            itertools.product(
                self.pkt_sizes,
                self.nb_cores,
                self.queues_per_core,
                self.cpu_clocks,
                self.loads,
            )
        )

        task_id = step_progress.add_task(self.name, total=len(experiments))

        for (pkt_size, cores, q_per_core, cpu_clock, load) in experiments:
            save_file_name = self._get_save_file_name(
                pkt_size, cores, q_per_core, cpu_clock, load
            )

            exp_str = f"{pkt_size},{cores},{q_per_core},{cpu_clock},{load}"

            if save_file_name.exists():
                print(f"Skipping: {save_file_name}")
                step_progress.update(task_id, advance=1)
                continue

            step_progress.update(task_id, description=f"({exp_str})")

            self.dut.set_cpu_clock(cpu_clock)

            if "pcap" in self.pktgen_args:
                raise NotImplementedError
            else:
                pkt_size = self.pktgen_args.get("pkt_size", pkt_size)
                nb_src = self.pktgen_args.get("nb_src", 1)
                nb_dst = self.pktgen_args.get("nb_dst", q_per_core * cores)
                self.pktgen.set_params(pkt_size, nb_src, nb_dst)

            self.dut.start(cores, q_per_core)
            self.dut.wait_ready()

            self.pktgen.start(load, 0)
            time.sleep(1)

            self.measure_dut(save_file_name)

            self.pktgen.stop()
            self.dut.stop()

            with open(self.base_save_name, "a") as f:
                f.write(f"{exp_str},{self.pktgen.get_rx_throughput()}\n")

            step_progress.update(task_id, advance=1)

        step_progress.update(task_id, visible=False)

    def measure_dut(self, save_file_name):
        raise NotImplementedError


class PcieBwExperiment(MeasureDutExperiment):
    def measure_dut(self, save_file_name):
        ssh_client = get_ssh_client(self.dut.get_hostname())

        cmd = remote_command(ssh_client, PCIE_BW_COMMAND, pty=True)
        time.sleep(self.target_duration)
        cmd.send(b"\x03")  # Ctrl+C.

        watch_command(cmd, stdout=self.verbose, stderr=self.verbose)

        ssh_client.close()
        del ssh_client

        download_file(
            self.dut.get_hostname(), PCIE_BW_OUT_FILE, save_file_name
        )

        # Remove null bytes from file.
        with open(save_file_name, "rb") as f:
            data = f.read()
        with open(save_file_name, "wb") as f:
            f.write(data.replace(b"\x00", b""))


class L1dMissExperiment(MeasureDutExperiment):
    def measure_dut(self, save_file_name):
        ssh_client = get_ssh_client(self.dut.get_hostname())

        cmd = remote_command(ssh_client, L1D_MISS_COMMAND, pty=True)
        time.sleep(self.target_duration)
        cmd.send(b"\x03")  # Ctrl+C.

        watch_command(cmd, stdout=self.verbose, stderr=self.verbose)

        ssh_client.close()
        del ssh_client

        download_file(
            self.dut.get_hostname(), L1D_MISS_OUT_FILE, save_file_name
        )


class ExperimentTracker:
    def __init__(self) -> None:
        self.overall_progress = Progress(
            TimeElapsedColumn(),
            BarColumn(),
            TimeRemainingColumn(),
            TextColumn("{task.description}"),
        )
        self.experiment_iters_progress = Progress(
            TextColumn("  "),
            TextColumn(
                "[bold blue]{task.fields[name]}: " "{task.percentage:.0f}%"
            ),
            BarColumn(),
            TimeRemainingColumn(),
            TextColumn("{task.description}"),
        )
        self.step_progress = Progress(
            TextColumn("  "),
            TimeElapsedColumn(),
            TextColumn("[bold purple]"),
            BarColumn(),
            TimeRemainingColumn(),
            TextColumn("{task.description}"),
        )
        self.progress_group = Group(
            Group(self.step_progress, self.experiment_iters_progress),
            self.overall_progress,
        )
        self.experiments: list[Experiment] = []

    def add_experiment(self, experiment: Experiment) -> None:
        self.experiments.append(experiment)

    def run_experiments(self):
        with Live(self.progress_group):
            nb_exps = len(self.experiments)
            overall_task_id = self.overall_progress.add_task("", total=nb_exps)

            for i, exp in enumerate(self.experiments):
                description = (
                    f"[bold #AAAAAA]({i} out of {nb_exps} experiments)"
                )
                self.overall_progress.update(
                    overall_task_id, description=description
                )
                exp.run_many(
                    self.experiment_iters_progress, self.step_progress
                )
                self.overall_progress.update(overall_task_id, advance=1)

            self.overall_progress.update(
                overall_task_id, description="[bold green] All done!"
            )


# cpu_clocks = [1200000, 1300000, 1500000, 1600000, 1700000, 1800000, 2000000,
#               2100000, 2200000, 2300000, 2500000, 2600000, 2700000, 2800000,
#               3000000, 3100000]
cpu_clocks = [1200000, 1600000, 2000000, 2300000, 2700000, 3100000]
max_clock = max(cpu_clocks)

throughput_loads_gbps = [1, 10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 99, 100]
throughput_loads = [load * 1_000_000_000 for load in throughput_loads_gbps]

# Packet sizes to be used according to RFC 2544.
# pkt_sizes = [64, 128, 256, 512, 1024, 1280, 1518]
pkt_sizes = [64, 128, 256, 512, 1024, 1518]

nb_cycles = [0, 100, 200, 300, 400, 500, 600, 700, 800, 900, 1000]

iterations = 10


def norman_experiments(
    data_dir: Path, load_bitstream: bool, lat: bool
) -> list[Experiment]:
    skip_config = not load_bitstream

    dut_log_file = open(DUT_LOG_FILE, "a")
    pktgen_log_file = open(PKTGEN_LOG_FILE, "a")

    dut_dp = NormanDataplane(
        NORMAN_DUT_FPGA_ID,
        DUT_HOSTNAME,
        NORMAN_PATH,
        verbose=True,
        log_file=dut_log_file,
        load_bitstream=load_bitstream,
        skip_config=skip_config,
        latency_opt=lat,
    )
    dut_dp.get_stats()
    pktgen_dp = NormanDataplane(
        PKTGEN_NORMAN_FPGA_ID,
        PKTGEN_HOSTNAME,
        NORMAN_PATH,
        verbose=True,
        log_file=pktgen_log_file,
        load_bitstream=load_bitstream,
        skip_config=skip_config,
    )

    pktgen = NormanPktgen(
        pktgen_dp,
        multicore=True,
        verbose=True,
        check_tx_rate=True,
        pcie_addr=PKTGEN_PCIE_ADDR_NORMAN,
        log_file=pktgen_log_file,
    )

    # Run setup.
    ssh_client = get_ssh_client(DUT_HOSTNAME)
    setup_cmd = remote_command(
        ssh_client, RUN_SETUP_CMD, pty=True, print_command=True
    )
    watch_command(setup_cmd, stdout=dut_log_file, stderr=dut_log_file)

    ssh_client.close()
    del ssh_client

    lat_prefix = "_lat" if lat else ""

    experiments: list[
        PcieBwExperiment | ThroughputExperiment | LatencyExperiment
    ] = [
        PcieBwExperiment(
            "Norman PCIe bandwidth",
            iterations=1,
            base_save_name=data_dir / Path(f"norman{lat_prefix}_pcie_bw.csv"),
            dut=NormanEchoDut(
                dut_dp, NORMAN_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1, 2, 4, 8],
            queues_per_core=[4],
            cpu_clocks=[max_clock],
            loads=[100_000_000_000],
            target_duration=30,
        ),
        ThroughputExperiment(
            "Norman throughput vs. cores",
            iterations=iterations,
            save_name=data_dir / Path(f"norman{lat_prefix}_throughput.csv"),
            dut=NormanEchoDut(
                dut_dp, NORMAN_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=pkt_sizes,
            nb_cores=[1, 2, 4, 8],
            queues_per_core=[2, 4],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[DEFAULT_NB_DDIO_WAYS],
            precision=100_000_000,
        ),
        # ThroughputExperiment(
        #     "Norman throughput vs. cycles",
        #     iterations=iterations,
        #     save_name=data_dir / Path(f"norman{lat_prefix}_throughput.csv"),
        #     dut=NormanEchoDut(
        #         dut_dp, NORMAN_DUT_PCIE_ADDR, log_file=dut_log_file
        #     ),
        #     pktgen=pktgen,
        #     pkt_sizes=[64, 1518],
        #     nb_cores=[1],
        #     queues_per_core=[4],
        #     cpu_clocks=[max_clock],
        #     nb_cycles=nb_cycles,
        #     ddio_ways=[DEFAULT_NB_DDIO_WAYS],
        #     precision=100_000_000,
        # ),
        ThroughputExperiment(
            "Norman throughput vs. pkt queues",
            iterations=iterations,
            save_name=data_dir / Path(f"norman{lat_prefix}_throughput.csv"),
            dut=NormanEchoDut(
                dut_dp, NORMAN_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=pkt_sizes,
            nb_cores=[1],
            queues_per_core=[1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[DEFAULT_NB_DDIO_WAYS],
            precision=100_000_000,
        ),
        ThroughputExperiment(
            "Norman throughput vs. pkt queues (2 cores)",
            iterations=iterations,
            save_name=data_dir / Path(f"norman{lat_prefix}_throughput.csv"),
            dut=NormanEchoDut(
                dut_dp, NORMAN_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[2],
            queues_per_core=[1, 2, 4, 8, 16, 32, 64, 128, 256, 512],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[DEFAULT_NB_DDIO_WAYS],
            precision=100_000_000,
        ),
        ThroughputExperiment(
            "Norman throughput vs. pkt queues (4 cores)",
            iterations=iterations,
            save_name=data_dir / Path(f"norman{lat_prefix}_throughput.csv"),
            dut=NormanEchoDut(
                dut_dp, NORMAN_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[4],
            queues_per_core=[1, 2, 4, 8, 16, 32, 64, 128, 256],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[DEFAULT_NB_DDIO_WAYS],
            precision=100_000_000,
        ),
        ThroughputExperiment(
            "Norman throughput vs. pkt queues (8 cores)",
            iterations=iterations,
            save_name=data_dir / Path(f"norman{lat_prefix}_throughput.csv"),
            dut=NormanEchoDut(
                dut_dp, NORMAN_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[8],
            queues_per_core=[1, 2, 4, 8, 16, 32, 64, 128],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[DEFAULT_NB_DDIO_WAYS],
            precision=100_000_000,
        ),
        LatencyExperiment(
            "Norman RTT vs. load",
            iterations=1,
            base_save_name=data_dir / Path(f"norman{lat_prefix}_hist.csv"),
            dut=NormanEchoDut(
                dut_dp, NORMAN_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=[64, 128, 256, 512, 1024, 1518],
            nb_cores=[1],
            queues_per_core=[4],
            cpu_clocks=[max_clock],
            throughput_loads=throughput_loads,
            always_save=True,
        ),
        LatencyExperiment(  # HACK
            "Norman RTT vs. load LAT",
            iterations=1,
            base_save_name=data_dir / Path(f"norman{lat_prefix}_hist.csv"),
            dut=NormanEchoDut(
                dut_dp, NORMAN_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=[64, 1518],
            nb_cores=[1],
            queues_per_core=[4],
            cpu_clocks=[max_clock],
            throughput_loads=throughput_loads,
            always_save=True,
        ),
        LatencyExperiment(
            "Norman (desc per pkt) RTT vs. load",
            iterations=1,
            base_save_name=(
                data_dir / Path(f"norman{lat_prefix}_desc_per_pkt_hist.csv")
            ),
            dut=NormanEchoDut(
                dut_dp,
                NORMAN_DUT_PCIE_ADDR,
                desc_per_pkt=True,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1],
            queues_per_core=[1, 4],
            cpu_clocks=[max_clock],
            throughput_loads=throughput_loads,
            always_save=True,
        ),
        ThroughputExperiment(
            "Norman Maglev throughput (1000, 1048576)",
            iterations=iterations,
            save_name=(
                data_dir
                / Path(
                    f"norman{lat_prefix}_maglev_throughput_1000_1048576.csv"
                )
            ),
            dut=NormanMaglevDut(
                dut_dp,
                NORMAN_DUT_PCIE_ADDR,
                nb_backends=1000,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1, 2, 4, 8],
            queues_per_core=[4],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[0, 1, 2, 4, 8, 11],
            precision=100_000_000,
            pktgen_args=dict(nb_src=1, nb_dst=1048576),
        ),
        ThroughputExperiment(
            "Norman Maglev throughput (1000, 16)",
            iterations=iterations,
            save_name=(
                data_dir
                / Path(f"norman{lat_prefix}_maglev_throughput_1000_16.csv")
            ),
            dut=NormanMaglevDut(
                dut_dp,
                NORMAN_DUT_PCIE_ADDR,
                nb_backends=1000,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1, 2, 4, 8],
            queues_per_core=[4],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[DEFAULT_NB_DDIO_WAYS],
            precision=100_000_000,
            pktgen_args=dict(nb_src=1, nb_dst=16),
        ),
        ThroughputExperiment(
            "Norman throughput vs. clock frequency",
            iterations=iterations,
            save_name=data_dir / Path(f"norman{lat_prefix}_throughput.csv"),
            dut=NormanEchoDut(
                dut_dp, NORMAN_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=pkt_sizes,
            nb_cores=[1],
            queues_per_core=[4],
            cpu_clocks=cpu_clocks,
            nb_cycles=[0],
            ddio_ways=[DEFAULT_NB_DDIO_WAYS],
            precision=100_000_000,
        ),
    ]

    if not lat:
        experiments.append(
            ThroughputExperiment(
                "Norman (many dsc queues) throughput vs. pkt queues",
                iterations=iterations,
                save_name=(
                    data_dir / Path("norman_mult_dsc_queue_throughput.csv")
                ),
                dut=NormanEchoDut(
                    dut_dp, NORMAN_DUT_PCIE_ADDR, many_dsc_queues=True
                ),
                pktgen=pktgen,
                pkt_sizes=[64],
                nb_cores=[1],
                queues_per_core=[1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024],
                cpu_clocks=[max_clock],
                nb_cycles=[0],
                ddio_ways=[DEFAULT_NB_DDIO_WAYS],
                precision=100_000_000,
            )
        )

    return experiments


def dpdk_experiments(
    data_dir: Path, load_bitstream: bool, dpdk_type: str
) -> list[Experiment]:
    skip_config = not load_bitstream

    dut_log_file = open(DUT_LOG_FILE, "a")
    pktgen_log_file = open(PKTGEN_LOG_FILE, "a")

    pktgen_dp = NormanDataplane(
        PKTGEN_DPDK_FPGA_ID,
        PKTGEN_HOSTNAME,
        NORMAN_PATH,
        verbose=True,
        log_file=pktgen_log_file,
        load_bitstream=load_bitstream,
        skip_config=skip_config,
    )

    # We use a fixed large number of flows to make good use of RSS. This makes
    # sure that we are being generous to DPDK.
    nb_dst = 1024

    pktgen = NormanPktgen(
        pktgen_dp,
        multicore=True,
        verbose=True,
        check_tx_rate=True,
        pcie_addr=PKTGEN_PCIE_ADDR_DPDK,
        log_file=pktgen_log_file,
    )

    # Run setup.
    ssh_client = get_ssh_client(DUT_HOSTNAME)
    setup_cmd = remote_command(
        ssh_client, RUN_SETUP_CMD, pty=True, print_command=True
    )
    watch_command(setup_cmd, stdout=dut_log_file, stderr=dut_log_file)

    ssh_client.close()
    del ssh_client

    experiments: list[
        PcieBwExperiment | ThroughputExperiment | LatencyExperiment
    ] = [
        PcieBwExperiment(
            "DPDK PCIe bandwidth",
            iterations=1,
            base_save_name=data_dir / Path(f"dpdk_{dpdk_type}_pcie_bw.csv"),
            dut=DpdkEchoDut(
                DUT_HOSTNAME, DPDK_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1, 2, 4, 8],
            queues_per_core=[1],
            cpu_clocks=[max_clock],
            loads=[100_000_000_000],
            target_duration=30,
            pktgen_args=dict(nb_src=1, nb_dst=nb_dst),
        ),
        ThroughputExperiment(
            "DPDK Maglev throughput (1000, 1048576)",
            iterations=iterations,
            save_name=(
                data_dir
                / Path(f"dpdk_{dpdk_type}_maglev_throughput_1000_1048576.csv")
            ),
            dut=DpdkMaglevDut(
                DUT_HOSTNAME,
                DPDK_DUT_PCIE_ADDR,
                nb_backends=1000,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1, 2, 4, 8],
            queues_per_core=[1],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[0, 1, 2, 4, 8, 11],
            precision=100_000_000,
            pktgen_args=dict(nb_src=1, nb_dst=1048576),
        ),
        ThroughputExperiment(
            "DPDK Maglev throughput (1000, 16)",
            iterations=iterations,
            save_name=(
                data_dir
                / Path(f"dpdk_{dpdk_type}_maglev_throughput_1000_16.csv")
            ),
            dut=DpdkMaglevDut(
                DUT_HOSTNAME,
                DPDK_DUT_PCIE_ADDR,
                nb_backends=1000,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1, 2, 4, 8],
            queues_per_core=[1],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[DEFAULT_NB_DDIO_WAYS],
            precision=100_000_000,
            pktgen_args=dict(nb_src=1, nb_dst=16),
        ),
        ThroughputExperiment(
            "DPDK throughput vs. cores",
            iterations=iterations,
            save_name=data_dir / Path(f"dpdk_{dpdk_type}_throughput.csv"),
            dut=DpdkEchoDut(
                DUT_HOSTNAME, DPDK_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=pkt_sizes,
            nb_cores=[1, 2, 4, 8],
            queues_per_core=[1],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[DEFAULT_NB_DDIO_WAYS],
            precision=100_000_000,
            pktgen_args=dict(nb_src=1, nb_dst=nb_dst),
        ),
        LatencyExperiment(
            "DPDK RTT vs. load",
            iterations=1,
            base_save_name=data_dir / Path(f"dpdk_{dpdk_type}_hist.csv"),
            dut=DpdkEchoDut(
                DUT_HOSTNAME, DPDK_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=pkt_sizes,
            nb_cores=[1],
            queues_per_core=[1],
            cpu_clocks=[max_clock],
            throughput_loads=throughput_loads,
            always_save=True,
            pktgen_args=dict(nb_src=1, nb_dst=nb_dst),
        ),
        ThroughputExperiment(
            "DPDK throughput vs. cycles",
            iterations=iterations,
            save_name=data_dir / Path(f"dpdk_{dpdk_type}_throughput.csv"),
            dut=DpdkEchoDut(
                DUT_HOSTNAME, DPDK_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=pkt_sizes,
            nb_cores=[1],
            queues_per_core=[1],
            cpu_clocks=[max_clock],
            nb_cycles=nb_cycles,
            ddio_ways=[DEFAULT_NB_DDIO_WAYS],
            precision=100_000_000,
            pktgen_args=dict(nb_src=1, nb_dst=nb_dst),
        ),
        ThroughputExperiment(
            "DPDK throughput vs. clock frequency",
            iterations=iterations,
            save_name=data_dir / Path(f"dpdk_{dpdk_type}_throughput.csv"),
            dut=DpdkEchoDut(
                DUT_HOSTNAME, DPDK_DUT_PCIE_ADDR, log_file=dut_log_file
            ),
            pktgen=pktgen,
            pkt_sizes=[64, 1024, 1518],
            nb_cores=[1],
            queues_per_core=[1],
            cpu_clocks=cpu_clocks,
            nb_cycles=[0],
            ddio_ways=[DEFAULT_NB_DDIO_WAYS],
            precision=100_000_000,
            pktgen_args=dict(nb_src=1, nb_dst=nb_dst),
        ),
    ]

    return experiments


@click.command()
@click.argument("data_dir")
@click.option(
    "--load-bitstream/--no-load-bitstream",
    default=True,
    show_default=True,
    help="Enable/Disable FPGA bitstream reload.",
)
@click.option(
    "--dpdk",
    type=click.Choice(["e810"], case_sensitive=False),
    help="Run experiments for DPDK instead of Norman.",
)
@click.option(
    "--lat/--tpt",
    default=False,
    show_default=True,
    help="Throughput/Latency optimized (for Norman only)",
)
@click.option(
    "--filter",
    "-f",
    multiple=True,
    help="Filter experiments by name. Multiple filters are treated as OR.",
)
def main(data_dir, load_bitstream, dpdk, lat, filter):
    data_dir = Path(data_dir)

    if dpdk is not None:
        experiments = dpdk_experiments(data_dir, load_bitstream, dpdk)
    else:
        experiments = norman_experiments(data_dir, load_bitstream, lat)

    exp_tracker = ExperimentTracker()

    for exp in experiments:
        if filter:
            for f in filter:
                if f in exp.name:
                    break
            else:
                continue
        exp_tracker.add_experiment(exp)

    exp_tracker.run_experiments()


if __name__ == "__main__":
    main()
