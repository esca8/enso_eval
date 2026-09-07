#!/usr/bin/env python3

import asyncio
import itertools
import subprocess
import sys
import tempfile
import time

from collections import defaultdict
from pathlib import Path
from typing import Any, Optional, TextIO, Union

import click

from rich.console import Group, Console
from rich.live import Live
from rich.progress import (
    BarColumn,
    Progress,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)

from netexp.helpers import (
    set_host_clock,
    download_file,
    LocalHost,
    RemoteHost,
    get_host_from_hostname,
)
from netexp.pktgen.dpdk import DpdkConfig
from netexp.throughput import zero_loss_throughput

from enso.ensogen import EnsoGen
from enso.enso_nic import EnsoNic

from set_constants import set_constants

console = Console()

if sys.version_info < (3, 9, 0):
    raise RuntimeError("Python 3.9 or a more recent version is required.")


async def update_remote_repos(
    hostname_paths: dict[str, str], hostname_logs: dict[str, TextIO]
) -> None:
    """Run rsync to update the remote repos."""
    local_enso_eval_path = Path(__file__).resolve().parent

    # Run git ls-files --exclude-standard -oi --directory to get the list of
    # files to exclude and save it to a temporary file.
    excluded_files = tempfile.NamedTemporaryFile()
    get_ignore_files_cmd = [
        "git",
        "ls-files",
        "--exclude-standard",
        "-oi",
        "--directory",
    ]

    subprocess.run(
        get_ignore_files_cmd,
        stdout=excluded_files,
        stderr=subprocess.DEVNULL,
        cwd=local_enso_eval_path,
    )
    subprocess.run(
        get_ignore_files_cmd,
        stdout=excluded_files,
        stderr=subprocess.DEVNULL,
        cwd=local_enso_eval_path / "enso",
    )

    # Also ignore .git.
    excluded_files.write(b".git\n")
    excluded_files.write(b"enso/.git\n")
    excluded_files.flush()

    async def update_remote_repo(
        hostname: str, path: str, log: TextIO, excluded_files_name: str
    ) -> None:
        """Update a remote repo."""

        # Create path on remote host if it does not exist.
        host = get_host_from_hostname(hostname)
        host.run_command(f"mkdir -p {path}", print_command=log)

        rsync_cmd = [
            "rsync",
            "-rlptzv",
            "--progress",
            "--exclude-from",
            excluded_files_name,
            f"{local_enso_eval_path}/",
            f"{hostname}:{path}",
        ]

        subprocess.run(rsync_cmd, stdout=log, stderr=log)

        bitstream_path = "enso/scripts/alt_ehipc2_hw.sof"

        # Also sync the bitstream.
        rsync_cmd = [
            "rsync",
            "-rlptzv",
            "--progress",
            f"{local_enso_eval_path}/{bitstream_path}",
            f"{hostname}:{path}/{bitstream_path}",
        ]
        subprocess.run(rsync_cmd, stdout=log, stderr=log)

    update_tasks = []
    for hostname, path in hostname_paths.items():
        update_tasks.append(
            asyncio.create_task(
                update_remote_repo(
                    hostname,
                    path,
                    hostname_logs[hostname],
                    excluded_files.name,
                )
            )
        )

    for task in update_tasks:
        await task

    del excluded_files


async def setup_remote_repos(
    hostname_paths: dict[str, str], hostname_logs: dict[str, TextIO]
) -> None:
    """Run setup script in the remote repos."""

    async def run_setup(hostname: str, path: str, log: TextIO) -> None:
        # TODO kagupta: Add setup commands for hermes run here as well. 
        host = get_host_from_hostname(hostname)
        print(f"command: {path}/enso/setup.sh")
        host_setup = host.run_command(
            f"{path}/enso/setup.sh", source_bashrc=True
        )
        host_setup.watch(stdout=log, stderr=log)
        if host_setup.recv_exit_status() != 0:
            raise RuntimeError(f"{hostname} setup failed.")

        del host

    setup_tasks = []
    for hostname, path in hostname_paths.items():
        setup_tasks.append(
            asyncio.create_task(
                run_setup(hostname, path, hostname_logs[hostname])
            )
        )

    for task in setup_tasks:
        await task


def set_ddio_ways(
    host: Union[LocalHost, RemoteHost],
    device_bus: str,
    nb_ways: int,
    total_nb_ways: int,
    config: dict[str, Any],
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

    cmd = host.run_command(
        f"{config['paths']['change_ddio_cmd']} 0x{device_bus} {enable_ddio}",
        print_command=log_file,
    )
    cmd.watch(stdout=log_file, stderr=log_file)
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

    cmd = host.run_command(f"sudo wrmsr 0xc8b {hex(ddio_mask)}")
    cmd.watch(stdout=log_file, stderr=log_file)

    status = cmd.recv_exit_status()

    if status != 0:
        raise RuntimeError(
            f"Could not change the number of DDIO ways to {nb_ways}"
        )


class Dut:
    def __init__(
        self, config: dict[str, Any], log_file: Union[bool, TextIO] = False
    ) -> None:
        self.log_file = log_file
        self.config = config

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
    
    def warmup(self, pktgen: EnsoGen,
        pkt_size: int,
        max_throughput: int = 1_000_000_000,
        precision: int = 100_000_000,
        warmup_duration: int = 5) -> int: 
        if warmup_duration > 0:
            pps = max_throughput / ((pkt_size + 20) * 8)
            nb_pkts = int(pps * warmup_duration)
            pktgen.start(max_throughput, nb_pkts)
            pktgen.wait_transmission_done()
        

    def zero_loss_throughput(
        self,
        pktgen: EnsoGen,
        pkt_size: int,
        max_throughput: int = 100_000_000_000,
        precision: int = 100_000_000,
        warmup_duration: int = 5,  # seconds.
    ) -> int:
        self.wait_ready()

        # Warmup.
        if warmup_duration > 0:
            pps = max_throughput / ((pkt_size + 20) * 8)
            nb_pkts = int(pps * warmup_duration)
            pktgen.start(max_throughput, nb_pkts)
            pktgen.wait_transmission_done()

        throughput = zero_loss_throughput(
            pktgen,
            pkt_size,
            max_throughput=max_throughput,
            precision=precision,
            target_duration=5,
            log_file=pktgen.log_file,
        )
        return throughput


class MultiCoreDut(Dut):
    def __init__(
        self,
        cpu_clock: int,
        pcie_device_addr: str,
        config: dict[str, Any],
        nb_llc_ways: Optional[int] = None,
        nb_ddio_ways: Optional[int] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(config=config, **kwargs)

        self.core_clocks = {}
        self.last_ddio_setting = {}
        self.cpu_clock = cpu_clock
        self.pcie_device_addr = pcie_device_addr

        if nb_llc_ways is None:
            nb_llc_ways = self.config["extra"]["nb_llc_ways"]
            if nb_llc_ways is None:
                raise ValueError(
                    "nb_llc_ways must be set in the configuration"
                )

        if nb_ddio_ways is None:
            nb_ddio_ways = self.config["extra"]["default_nb_ddio_ways"]
            if nb_ddio_ways is None:
                raise ValueError(
                    "default_nb_ddio_ways must be set in the configuration"
                )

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

    @property
    def host(self) -> Union[LocalHost, RemoteHost]:
        raise NotImplementedError

    def get_hostname(self) -> str:
        raise NotImplementedError

    def apply_clock_to_cores(self, nb_cores: int) -> None:
        wait_for_clock = False

        for i in range(nb_cores):
            if self.core_clocks.get(i, None) != self.cpu_clock:
                # set_host_clock(self.host, self.cpu_clock, [i])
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

        set_ddio_ways(
            self.host,
            device_bus,
            self.nb_ddio_ways,
            self.nb_llc_ways,
            config=self.config,
            log_file=self.log_file,
        )
        self.last_ddio_setting[device_bus] = self.nb_ddio_ways

class HermesEchoDut(MultiCoreDut):
    def __init__(
        self,
        nic: EnsoNic,
        pcie_device_addr: str,
        config: dict[str, Any],
        notif_per_pkt: bool = False,
        cpu_clock: int = 0,
        many_dsc_queues: bool = False,
        verbose: bool = False,
        cmd: Optional[str] = None,
        batch_work: bool = False,
        mpstat: bool = False,
        **kwargs: Any, 
    ) -> None:
        super().__init__(cpu_clock, pcie_device_addr, config=config, **kwargs)

        self.nic = nic
        self.notif_per_pkt = notif_per_pkt
        self.many_dsc_queues = many_dsc_queues
        self.verbose = verbose
        self.sw_instances = []

        if cmd is None:
            cmd = config["paths"]["dut_hermes_echo_event_cmd"]
        self.cmd = cmd
        
        self.batch_work = batch_work
        if batch_work:
            self.batch_cmd = config["paths"]["dut_hermes_batch_cmd"]
        # Optional file capturing the batch app's per-second `BATCH_RATE` lines
        # (set by HermesLatencyExperiment.run()). Falls back to log_file.
        self.batch_log_file = None

        self.mpstat = mpstat
        if mpstat:
            self.mpstat_cmd = config["paths"]["dut_mpstat_cmd"]
        
        self.shinkansen_cmd = config["paths"]["dut_shinkansen_echo_cmd"]

    def start(
        self, nb_cores: int, nb_uthreads:int, nb_apps:int, queues_per_uthread: int = 2,
         application_id: int = 0, starting_core: int = 0
    ) -> None:
        if len(self.sw_instances)>0:
            raise RuntimeError("Program already running")

        if self.notif_per_pkt:
            self.nic.enable_desc_per_pkt()

        
        shinkansen_cmd = f"{self.shinkansen_cmd} {nb_cores} --nb-cores {nb_cores}"
        print("Running shinkansen: ", shinkansen_cmd)
        
        self.sk_instance = self.nic.host.run_command(
            shinkansen_cmd,
            pty=True,
            print_command=self.log_file,
        )
        
        self.sk_instance.watch(
            keyboard_int=self.stop,
            stdout=True,
            stderr=True,
            stop_pattern="Starting Enso control plane",
        )
        
        print("Ran shinkansen")
            
        for i in range(nb_apps):
            echo_cmd = f"{self.cmd} {nb_cores} {nb_uthreads} {queues_per_uthread} 0 {i}"
            print("Running echo: ", echo_cmd)
            sw_instance = self.nic.host.run_command(
                echo_cmd,
                pty=True,
                print_command=self.log_file,
            )
            
            sw_instance.watch(
                keyboard_int=self.stop,
                stdout=True,
                stderr=True,
                stop_pattern="All uthreads activated!",
            )
            
            self.sw_instances.append(sw_instance)
        
            print("Ran echo")
            
        if (self.batch_work):
            batch_cmd = f"{self.batch_cmd} {nb_cores} {nb_cores} {nb_apps}"
            print("running batch: ", batch_cmd)
            # Route the batch `command:` phase marker to the batch log so the
            # per-second BATCH_RATE lines can be split per load downstream.
            batch_log = self.batch_log_file if self.batch_log_file is not None \
                else self.log_file
            self.batch_instance = self.nic.host.run_command(
                batch_cmd,
                pty=True,
                print_command=batch_log,
            )
            
            self.batch_instance.watch(
                keyboard_int=self.stop,
                stdout=True,
                stderr=True,
                stop_pattern="All uthreads activated!",
            )
            print("ran batch")
        
        if (self.mpstat):
            mpstat_cmd = f"{self.mpstat_cmd}"
            print("running mpstat: ", mpstat_cmd)
            self.mpstat_instance = self.nic.host.run_command(
                mpstat_cmd,
                pty=True,
                print_command=self.log_file,
            )
            
        self.running_starting_core = starting_core
        self.running_nb_cores = nb_cores
        self.running_nb_uthreads = nb_uthreads
        self.running_queues_per_uthread = queues_per_uthread
        self.running_application_id = application_id

    def restart(self) -> None:
        if self.sw_instance is None:
            raise RuntimeError("DUT not running")
        self.stop()
        self.wait_stop()
        self.start(
            self.running_nb_cores,
            self.running_nb_uthreads,
            self.running_queues_per_uthread,
            self.running_application_id,
            self.running_starting_core
        )
        self.wait_ready()

    def wait_ready(self) -> None:
        if len(self.sw_instances)==0 or self.sk_instance is None:
            raise RuntimeError("Program did not start")

        # If a sw instance already finished, something wrong happened.
        for i in range(len(self.sw_instances)):
            sw_instance = self.sw_instances[i]
            if sw_instance.exit_status_ready():
                raise RuntimeError("Program terminated before experiment")

    def stop(self) -> None:
        if len(self.sw_instances)==0:
            return
        
        if (self.mpstat):
            self.mpstat_instance.send(b"\x03")

        for sw_instance in self.sw_instances:
            sw_instance.send(b"\x03")  # Ctrl+C.
            sw_instance.watch(stdout=self.log_file, stderr=self.log_file)

        if (self.batch_work):
            batch_log = self.batch_log_file if self.batch_log_file is not None \
                else self.log_file
            self.batch_instance.send(b"\x03")
            self.batch_instance.watch(stdout=batch_log, stderr=batch_log)
        
        if self.notif_per_pkt:
            self.nic.disable_desc_per_pkt()
                
        self.sk_instance.send(b"\x03")  # Ctrl+C.
        self.sk_instance.watch(stdout=self.log_file, stderr=self.log_file)
            
        self.sw_instances = []
        self.sk_instance = None

    def wait_stop(self) -> None:
        pass

    @property
    def host(self) -> Union[LocalHost, RemoteHost]:
        return self.nic.host

    def get_hostname(self) -> str:
        return self.nic.host_name
 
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

class HermesThroughputExperiment(Experiment):
    def __init__(
        self,
        name: str,
        iterations: int,
        save_name: Path,
        dut: HermesEchoDut,
        pktgen: EnsoGen,
        pkt_sizes: list[int],
        nb_cores: list[int],
        nb_uthreads: list[int],
        nb_apps: list[int],
        queues_per_uthread: list[int],
        cpu_clocks: list[int],
        nb_cycles: list[int],
        ddio_ways: list[int],
        precision: int = 100_000_000,
        per_app: bool = False,
        pktgen_args: Optional[dict[str, int]] = None,
    ) -> None:
        super().__init__(name, iterations)
        self.save_name = save_name
        self.pktgen = pktgen
        self.pkt_sizes = pkt_sizes
        self.nb_cores = nb_cores
        self.nb_uthreads = nb_uthreads
        self.nb_apps = nb_apps
        self.queues_per_uthread = queues_per_uthread
        self.cpu_clocks = cpu_clocks
        self.nb_cycles = nb_cycles
        self.ddio_ways = ddio_ways
        self.precision = precision
        self.pktgen_args = pktgen_args or {}
        self.dut = dut
        self.per_app = per_app

        header = (
            "pkt_size,nb_cores,queues_per_uthread,cpu_clock,nb_cycles,ddio_ways,"
            "nb_uthreads,nb_apps,precision,throughput\n"
        )

        self.experiment_tracker = defaultdict(int)

        # If file exists, continue where we left.
        if self.save_name.exists():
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
                self.queues_per_uthread,
                self.cpu_clocks,
                self.nb_cycles,
                self.ddio_ways,
                self.nb_uthreads,
                self.nb_apps
            )
        )

        task_id = step_progress.add_task(self.name, total=len(experiments))

        for (
            pkt_size,
            cores,
            q_per_uthread,
            cpu_clock,
            cycles,
            ddio_way,
            uthreads,
            apps
        ) in experiments:
            if apps > 1 and apps >= cores:
                continue
            exp_str = (
                f"{pkt_size},{cores},{q_per_uthread},{cpu_clock},{cycles},"
                f"{ddio_way},{uthreads},{apps}"
            )
            print(exp_str)

            exp_str_with_precision = f"{exp_str},{self.precision}"

            if self.experiment_tracker[exp_str_with_precision] > current_iter:
                console.log(f"[orange1]Skipping: {exp_str_with_precision}")
                step_progress.update(task_id, advance=1)
                continue
                
            step_progress.update(task_id, description=f"({exp_str})")
            
            if "pcap" in self.pktgen_args:
                raise NotImplementedError
            else:
                pkt_size = self.pktgen_args.get("pkt_size", pkt_size)
                nb_src = self.pktgen_args.get("nb_src", 1)
                if self.per_app:
                    nb_dst = self.pktgen_args.get("nb_dst", q_per_uthread * uthreads)
                    self.pktgen.set_params(pkt_size, nb_src, nb_dst)
                else:
                    nb_dst = self.pktgen_args.get("nb_dst", q_per_uthread)
                    self.pktgen.set_params(pkt_size, nb_src, nb_dst)
            
            # self.dut.set_cpu_clock(cpu_clock)
            self.dut.set_ddio_ways(ddio_way)
            self.dut.start(cores, uthreads, apps, q_per_uthread, cycles)

            throughput = self.dut.zero_loss_throughput(
                self.pktgen, pkt_size, precision=self.precision
            )

            self.dut.stop()
            self.dut.wait_stop()

            with open(self.save_name, "a") as f:
                f.write(f"{exp_str_with_precision},{throughput}\n")

            step_progress.update(task_id, advance=1)

        step_progress.update(task_id, visible=False)

# ---------------------------------------------------------------------------
# Batch-throughput post-processing (Caladan-style, adapted for Hermes).
#
# batch_work prints `BATCH_RATE <ops_per_sec>` roughly once per second. The
# framework restarts batch per load and writes a `command:` marker each
# dut.start(), so the batch log is a sequence of per-load phases. We split on
# those markers, run dip detection per phase, and emit one row per phase to
# <base>-batch_rates.csv. Phases are emitted in load order; correlate by index.
# ---------------------------------------------------------------------------

BATCH_STATS_HEADER = (
    "phase_idx,batch_avg,batch_dip_avg,batch_min,batch_max,"
    "dip_secs,total_secs\n"
)


def _split_batch_log_by_phase(path: Path) -> list[list[str]]:
    """Split a batch log into per-phase chunks on `command: ` markers."""
    if not path.exists():
        return []
    with open(path) as f:
        text = f.read()
    parts = text.split("command: ")
    if len(parts) <= 1:
        return []
    # parts[0] is whatever preceded the first marker (usually empty). Drop it.
    chunks: list[list[str]] = []
    for p in parts[1:]:
        chunk_text = "command: " + p
        chunks.append(chunk_text.splitlines(keepends=True))
    return chunks


def _parse_phase_rates(chunk: list[str]) -> list[float]:
    """Extract per-second batch rates from one phase chunk.

    batch_work prints `BATCH_RATE <ops_per_sec>`; we match that tag (robust to
    any pty/log prefix) and parse the first token after it. Lines without the
    tag (the `command:` header, runtime banners) are skipped.
    """
    rates: list[float] = []
    tag = "BATCH_RATE "
    for line in chunk:
        idx = line.rfind(tag)
        if idx < 0:
            continue
        payload = line[idx + len(tag):].split()
        if not payload:
            continue
        try:
            rates.append(float(payload[0]))
        except ValueError:
            continue
    return rates


def _phase_stats(rates: list[float]) -> dict:
    """Per-phase batch stats with dip detection.

    While the LC load is inactive, batch saturates its cores; once ensogen
    transmits, shinkansen harvests cores and batch throughput drops. Any sample
    below the midpoint of [min, max] is "in dip"; dip_avg is the mean of those.
    Falls back to NaN when no clear dip is detectable.
    """
    out = {
        "avg": float("nan"),
        "dip_avg": float("nan"),
        "min": float("nan"),
        "max": float("nan"),
        "dip_secs": 0,
        "total_secs": len(rates),
    }
    if not rates:
        return out
    out["avg"] = sum(rates) / len(rates)
    out["min"] = min(rates)
    out["max"] = max(rates)

    if (len(rates) < 3 or out["max"] <= 0
            or (out["max"] - out["min"]) < 0.05 * out["max"]):
        return out  # no clear dip

    threshold = (out["min"] + out["max"]) / 2.0
    dip = [r for r in rates if r < threshold]
    if len(dip) >= 2:
        out["dip_avg"] = sum(dip) / len(dip)
        out["dip_secs"] = len(dip)
    return out


def _write_batch_stats_csv(batch_log_path: Path, batch_csv_path: Path,
                           quiet: bool = False) -> None:
    """Split a batch log into per-load phases and write one stats row each.

    quiet=True suppresses the per-phase/summary prints, for the incremental
    per-load rewrites (which happen ~once per load)."""
    chunks = _split_batch_log_by_phase(batch_log_path)
    if not chunks:
        if not quiet:
            print(f"No batch phases found in {batch_log_path}")
        return

    with open(batch_csv_path, "w") as f:
        f.write(BATCH_STATS_HEADER)
        for phase_idx, chunk in enumerate(chunks):
            rates = _parse_phase_rates(chunk)
            s = _phase_stats(rates)
            if not quiet:
                print(
                    f"  phase {phase_idx}: avg={s['avg']:.1f}, "
                    f"dip_avg={s['dip_avg']:.1f}, "
                    f"min={s['min']:.1f}, max={s['max']:.1f} "
                    f"({s['dip_secs']}/{s['total_secs']} samples in dip)"
                )
            f.write(
                f"{phase_idx},{s['avg']},{s['dip_avg']},"
                f"{s['min']},{s['max']},{s['dip_secs']},{s['total_secs']}\n"
            )
    if not quiet:
        print(f"Wrote {len(chunks)} phase row(s) to {batch_csv_path}")


class HermesLatencyExperiment(Experiment):
    def __init__(
        self,
        name: str,
        iterations: int,
        base_save_name: Path,
        dut: HermesEchoDut,
        pktgen: EnsoGen,
        pkt_sizes: list[int],
        nb_cores: list[int],
        nb_uthreads: list[int],
        nb_apps:list[int],
        queues_per_uthread: list[int],
        cpu_clocks: list[int],
        ddio_ways: list[int],
        throughput_loads: list[int],
        target_duration: int = 5,
        poisson: bool = False,
        always_save: bool = False,
        per_app: bool = False,
        pktgen_args: Optional[dict[str, int]] = None,
        distribution: str = "",
        batch_log_path: Optional[Path] = None,
    ) -> None:
        super().__init__(name, iterations)
        self.base_save_name = base_save_name
        self.batch_log_path = batch_log_path
        self.pktgen = pktgen
        self.pkt_sizes = pkt_sizes
        self.nb_cores = nb_cores
        self.nb_uthreads = nb_uthreads
        self.nb_apps = nb_apps
        self.queues_per_uthread = queues_per_uthread
        self.cpu_clocks = cpu_clocks
        self.ddio_ways = ddio_ways
        self.pktgen_args = pktgen_args or {}
        self.throughput_loads = throughput_loads
        self.throughput_loads.sort()
        self.target_duration = target_duration
        self.dut = dut
        self.per_app = per_app
        self.iter_nb = 0
        self.always_save = always_save
        self.distribution = distribution
        self.poisson = poisson

        throughput_header = (
            "pkt_size,nb_cores,queues_per_uthread,cpu_clock,ddio_ways,"
            "nb_uthreads,nb_apps,load,throughput\n"
        )

        if not self.base_save_name.exists():
            with open(self.base_save_name, "w") as f:
                f.write(throughput_header)
    
    def _get_stem_save_file_name(
        self,
        pkt_size: int,
        cores: int,
        q_per_uthread: int,
        uthreads: int,
        apps: int,
        ddio_ways: int,
        cpu_clock: int,
        load: int,
    ):
        stem = self.base_save_name.stem
        stem = f"{stem}-{pkt_size}_{cores}_{q_per_uthread}_{uthreads}__{apps}_{cpu_clock}_{ddio_ways}_{load}"
        return stem

    def _add_base_save_name(self, stem):
        return self.base_save_name.with_stem(stem)

    def _write_batch_rates(self, quiet: bool = False) -> None:
        """(Re)generate <base>-batch_rates.csv from the captured batch.log.

        Idempotent -- safe to call after every load so the CSV survives an
        interrupted run. No-op unless the batch antagonist is being logged."""
        if (self.batch_log_path is None or not self.dut.batch_work
                or self.dut.batch_log_file is None):
            return
        self.dut.batch_log_file.flush()
        stem = self.base_save_name.stem + "-batch_rates"
        _write_batch_stats_csv(
            self.batch_log_path, self._add_base_save_name(stem), quiet=quiet)

    def run(self, step_progress: Progress, current_iter: int) -> None:
        experiments = list(
            itertools.product(
                self.pkt_sizes,
                self.nb_cores,
                self.queues_per_uthread,
                self.cpu_clocks,
                self.ddio_ways,
                self.nb_uthreads,
                self.nb_apps
            )
        )

        task_total = len(experiments) * len(self.throughput_loads)
        task_id = step_progress.add_task(self.name, total=task_total)

        # Open a fresh batch log for this experiment so its phases (one per
        # load) don't mix with a previous experiment's. Only meaningful when
        # the batch antagonist runs.
        if self.batch_log_path is not None and self.dut.batch_work:
            self.dut.batch_log_file = open(self.batch_log_path, "w")

        for (pkt_size, 
             cores,  
             q_per_uthread,
             cpu_clock,
             ddio_way,
             uthreads,
             apps) in experiments:
            for i, load in enumerate(self.throughput_loads):
                stem = self._get_stem_save_file_name(pkt_size, cores, q_per_uthread, uthreads, apps, ddio_way, cpu_clock, load)
                save_file_name = self._add_base_save_name(stem)
                batch_stats_save_file_name = self._add_base_save_name(stem + "-batch_stats")
                stats_save_file_name = self._add_base_save_name(stem + "-stats")
                iokernel_stats_save_file_name = self._add_base_save_name(stem + "-iokernel_stats")
                mpstats_save_file_name = self._add_base_save_name(stem + "-mpstats")

                exp_str = (
                f"{pkt_size},{cores},{q_per_uthread},{cpu_clock},"
                f"{ddio_way},{uthreads},{apps},{load}"
                )
                if save_file_name.exists():
                    console.log(f"[orange1]Skipping: {save_file_name}")
                    step_progress.update(task_id, advance=1)
                    continue

                step_progress.update(task_id, description=f"({exp_str})")

                pps = load / ((pkt_size + 20) * 8)

                if "pcap" in self.pktgen_args:
                    raise NotImplementedError
                else:
                    pkt_size = self.pktgen_args.get("pkt_size", pkt_size)
                    nb_src = self.pktgen_args.get("nb_src", 1)
                    if self.per_app:
                        nb_dst = self.pktgen_args.get("nb_dst", q_per_uthread * uthreads)
                        self.pktgen.set_params(pkt_size, nb_src, nb_dst, pps)
                    else:
                        nb_dst = self.pktgen_args.get("nb_dst", q_per_uthread)
                        self.pktgen.set_params(pkt_size, nb_src, nb_dst, pps)

                self.dut.set_cpu_clock(cpu_clock)
                self.dut.start(cores, uthreads, apps, q_per_uthread)
                self.dut.wait_ready()

                # NOTE: warmup + run for 80% longer, drop 80%
                self.dut.warmup(self.pktgen, pkt_size, load)

                # Make sure RTT hist is enabled.

                og_rtt_hist = self.pktgen.rtt_hist
                self.pktgen.rtt_hist = True

                drop_pct = 80
                nb_pkts = int(pps * self.target_duration * (1 + drop_pct/100.0))
                
                self.pktgen.clean_stats()

                self.pktgen.start(load, nb_pkts, distribution = self.distribution, poisson=self.poisson, drop_pct=drop_pct)
                
                save_file = True
                try:
                    self.pktgen.wait_transmission_done()
                except RuntimeError as e:
                    # HACK(sadok): Should use proper Exception class.
                    if e.args[0] != "Error running EnsōGen":
                        raise
                    save_file = False or self.always_save

                nb_rx_pkts = self.pktgen.get_nb_rx_pkts()

                self.dut.stop()

                # Restore previous configuration.
                self.pktgen.rtt_hist = og_rtt_hist
                # self.pktgen.stats_delay = og_stats_delay

                # Do not save if error occurred in EnsōGen. This includes
                # not receiving all packets back, which indicates that the DUT
                # cannot keep up with the offered load.
                if not save_file:
                    steps = len(self.throughput_loads) - i
                    step_progress.update(task_id, advance=steps)
                    break

                if nb_rx_pkts > nb_pkts:
                    raise RuntimeError(
                        "Received more packets than sent. Measurement is "
                        "unreliable."
                    )
                print(f"Saved to: {save_file_name}")
                
                download_file(
                    self.pktgen.nic.host_name,
                    self.pktgen.hist_file,
                    str(save_file_name),
                    log_file=self.pktgen.log_file,
                )
                
                # download_file(
                #     self.dut.nic.host_name,
                #     "mpstat.log",
                #     str(mpstats_save_file_name),
                #     log_file=self.dut.log_file,
                # )
                
                # Only present when this experiment ran the batch antagonist;
                # the batch runtime writes batch_stats.csv on Ctrl+C. Guarding
                # avoids scp-ing a missing/stale file for batch_work=False runs.
                if self.dut.batch_work:
                    download_file(
                        self.dut.nic.host_name,
                        "batch_stats.csv",
                        str(batch_stats_save_file_name),
                        log_file=self.dut.log_file,
                    )

                download_file(
                    self.dut.get_hostname(),
                    "stats.csv",
                    str(stats_save_file_name),
                    log_file=self.dut.log_file,
                )

                download_file(
                    self.dut.get_hostname(),
                    "iokernel_stats.csv",
                    str(iokernel_stats_save_file_name),
                    log_file=self.dut.log_file,
                )

                with open(self.base_save_name, "a") as f:
                    f.write(f"{exp_str},{self.pktgen.get_rx_throughput()}\n")

                step_progress.update(task_id, advance=1)

                # Rewrite the batch rates CSV after each load so it survives an
                # interrupted run (idempotent; quiet to avoid progress spam).
                self._write_batch_rates(quiet=True)

        # Final verbose write (prints the per-phase summary), then close the log.
        self._write_batch_rates(quiet=False)
        if self.dut.batch_log_file is not None:
            self.dut.batch_log_file.close()
            self.dut.batch_log_file = None

        step_progress.update(task_id, visible=False)

class MeasureDutExperiment(Experiment):
    def __init__(
        self,
        name: str,
        iterations: int,
        base_save_name: Path,
        dut: MultiCoreDut,
        pktgen: EnsoGen,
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
                console.log(f"Skipping: {save_file_name}")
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

            self.pktgen.pktgen_cmd.watch(
                timeout=1,
                stdout=self.pktgen.log_file,
                stderr=self.pktgen.log_file,
            )

            self.pktgen.stop()
            self.dut.stop()

            with open(self.base_save_name, "a") as f:
                f.write(f"{exp_str},{self.pktgen.get_rx_throughput()}\n")

            step_progress.update(task_id, advance=1)

        step_progress.update(task_id, visible=False)

    def measure_dut(self, save_file_name):
        raise NotImplementedError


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


max_clock = 3100000

throughput_loads_gbps = [1, 10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 99, 100]
throughput_loads = [load * 1_000_000_000 for load in throughput_loads_gbps]

hermes_loads_gbps = [0.134, 0.268, 0.537, 0.672, 0.746, 0.79, 0.814, 0.84, 0.86, 0.88, 0.896]
hermes_loads = [load * 1_000_000_000 for load in hermes_loads_gbps]

hermes_less_loads_gbps = [0.134, 0.268, 0.537, 0.6, 0.63, 0.672, 0.7, 0.74, 0.77, 0.8]
hermes_less_loads = [load * 1_000_000_000 for load in hermes_less_loads_gbps]

hermes_large_loads_gbps = [0.1, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5]
hermes_large_loads = [load * 1_000_000_000 for load in hermes_large_loads_gbps]

hermes_larger_loads_gbps = [1, 1.5, 2, 2.5, 3, 4, 5]
hermes_larger_loads = [load * 1_000_000_000 for load in hermes_larger_loads_gbps]

hermes_small_gbps = [0.1, 0.134, 0.15, 0.175, 0.2, 0.225, 0.268, 0.35, 0.45, 0.537, 0.6, 0.672]
hermes_small_loads = [load * 1_000_000_000 for load in hermes_small_gbps]

hermes_largest_loads_gbps = [5, 7.5, 10, 20, 30, 40, 50]
hermes_largest_loads = [load * 1_000_000_000 for load in hermes_largest_loads_gbps]

pkt_sizes = [64, 128, 256, 512, 1024, 1518]

async def load_dut_nic(
    dut_log_file: TextIO,
    load_bitstream: bool,
    skip_config: bool,
    config: dict[str, Any],
) -> EnsoNic:
    with console.status("Loading DUT NIC"):
        dut_nic = EnsoNic(
            config["devices"]["dut_fpga_id"],
            config["paths"]["dut_enso_path"],
            host_name=config["hosts"]["dut"],
            verbose=False,
            log_file=dut_log_file,
            load_bitstream=load_bitstream,
            skip_config=skip_config,
        )
        dut_nic.get_stats()

    console.log("[green]Done loading DUT NIC")
    return dut_nic


async def load_pktgen(
    pktgen_log_file: TextIO,
    load_bitstream: bool,
    skip_config: bool,
    fpga_id: str,
    pcie_addr: str,
    config: dict[str, Any],
) -> EnsoGen:
    with console.status("Loading Pktgen NIC"):
        pktgen_nic = EnsoNic(
            fpga_id,
            config["paths"]["pktgen_enso_path"],
            host_name=config["hosts"]["pktgen"],
            verbose=False,
            log_file=pktgen_log_file,
            load_bitstream=load_bitstream,
            skip_config=skip_config,
        )

        pktgen = EnsoGen(
            pktgen_nic,
            pcie_addr=pcie_addr,
            log_file=pktgen_log_file,
        )

    console.log("[green]Done loading Pktgen NIC")
    return pktgen

async def load_pktgen_switch(
    pktgen_log_file: TextIO,
    load_bitstream: bool,
    skip_config: bool,
    fpga_id: str,
    pcie_addr: str,
    config: dict[str, Any],
) -> EnsoGen:
    with console.status("Loading PktgenSwitch NIC"):
        pktgen_nic = EnsoNic(
            fpga_id,
            config["paths"]["pktgen_enso_path"],
            host_name=config["hosts"]["pktgen"],
            verbose=False,
            log_file=pktgen_log_file,
            load_bitstream=load_bitstream,
            skip_config=skip_config,
        )

        pktgen = EnsoGen(
            pktgen_nic,
            pcie_addr=pcie_addr,
            log_file=pktgen_log_file,
        )

    console.log("[green]Done loading Pktgen NIC")
    return pktgen

async def run_setup(dut_log_file: TextIO, config: dict[str, Any]) -> None:
    with console.status("Running setup"):
        client = get_host_from_hostname(config["hosts"]["dut"])
        setup_cmd = client.run_command(
            (
                f"{config['paths']['dut_setup_cmd']} "
                f"{config['devices']['dpdk_dut_pcie']}"
            ),
            pty=True,
            print_command=dut_log_file,
        )
        setup_cmd.watch(stdout=dut_log_file, stderr=dut_log_file)
        del client
    console.log("[green]Done running setup")

async def hermes_experiments(
    data_dir: Path,
    load_bitstream: bool,
    iterations: int,
    dut_log_file: TextIO,
    pktgen_log_file: TextIO,
    config: dict[str, Any],
) -> list[Experiment]:
    skip_config = not load_bitstream

    load_dut_nic_task = asyncio.create_task(
        load_dut_nic(dut_log_file, load_bitstream, skip_config, config)
    )
    load_pktgen_task = asyncio.create_task(
        load_pktgen_switch(
            pktgen_log_file,
            load_bitstream,
            skip_config,
            config["devices"]["enso_pktgen_fpga_id"],
            config["devices"]["enso_pktgen_pcie"],
            config,
        )
    )

    dut_nic = await load_dut_nic_task

    run_setup_task = asyncio.create_task(run_setup(dut_log_file, config))

    pktgen = await load_pktgen_task
    await run_setup_task

    experiments: list[Experiment] = [
        HermesThroughputExperiment(
            "Hermes throughput vs. nb. uthreads (1 core)",
            iterations=iterations,
            save_name=data_dir / Path("hermes_throughput.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1],
            nb_uthreads=[2, 10, 20, 30, 40, 50, 60 , 70, 80, 90],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            precision=100_000_000,
        ),
        HermesLatencyExperiment(
            "Hermes RTT vs. nb. uthreads (1 core)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1],
            nb_uthreads=[2, 10, 20, 30, 40, 50, 60 , 70, 80, 90],
            nb_apps=[1],
            queues_per_uthread=[2],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=throughput_loads,
            always_save=True,
            per_app=False,
        ),
        HermesThroughputExperiment(
            "Hermes throughput vs. window size (1 core)",
            iterations=iterations,
            save_name=data_dir / Path("hermes_throughput.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1],
            nb_uthreads=[8],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            precision=100_000_000,
        ),
        HermesThroughputExperiment(
            "Hermes Throughput Scalability",
            iterations=iterations,
            save_name=data_dir / Path("hermes_throughput.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1],
            nb_uthreads=[8],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            precision=100_000_000,
        ),
        HermesThroughputExperiment(
            "Hermes throughput vs. nb. cores (100 uthreads)",
            iterations=iterations,
            save_name=data_dir / Path("hermes_throughput.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1,2,3,4,5,6,7,8,9,10,11,12,13,14],
            nb_uthreads=[100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            precision=100_000_000,
        ),
        HermesThroughputExperiment(
            "Hermes throughput vs. DDIO Ways (1 core)",
            iterations=iterations,
            save_name=data_dir / Path("hermes_throughput.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1],
            nb_uthreads=[10],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[2, 4, 6, 8, 10],
            precision=100_000_000,
        ),
        HermesThroughputExperiment(
            "Hermes throughput vs. Nb. Cores",
            iterations=iterations,
            save_name=data_dir / Path("hermes_throughput.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1, 2, 3, 4, 6, 7, 8],
            nb_uthreads=[90],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            precision=100_000_000,
        ),
        HermesThroughputExperiment(
            "Hermes throughput vs. Nb. Apps and Nb Cores",
            iterations=iterations,
            save_name=data_dir / Path("hermes_throughput.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[2, 3, 5, 9, 17],
            nb_uthreads=[10],
            nb_apps=[1, 2, 4, 8, 16],
            queues_per_uthread=[2],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            precision=100_000_000,
            per_app=True,
        ),
        HermesThroughputExperiment(
            "Hermes throughput vs. Nb Uthreads (High Window Size)",
            iterations=iterations,
            save_name=data_dir / Path("hermes_throughput.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1],
            nb_uthreads=[10, 20, 30, 40, 50, 60, 70, 80, 90],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            precision=100_000_000,
        ),
        HermesThroughputExperiment(
            "Hermes throughput vs. Nb Apps (High Uthreads, High Window Size)",
            iterations=iterations,
            save_name=data_dir / Path("hermes_throughput.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[5],
            nb_uthreads=[30, 40, 50],
            nb_apps=[4],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            nb_cycles=[0],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            precision=100_000_000,
            per_app=True,
        ), 
        HermesLatencyExperiment(
            "Hermes MMIO Write Time vs. Uthreads (2 cores)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[2],
            nb_uthreads=[2, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=[10 * 1_000_000_000],
            always_save=True,
            per_app=True,
        ),
        HermesLatencyExperiment(
            "Hermes MMIO Write Time vs. Cores (100 uthreads)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1,2,3,4,5,6,7,8,9,10,11,12,13,14],
            nb_uthreads=[100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=[10 * 1_000_000_000],
            always_save=True,
            per_app=True,
        ),
        HermesLatencyExperiment(
            "Hermes RTT vs. Uthreads vs. Loads (14 cores)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[400],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=hermes_loads,
            always_save=True,
            per_app=True,
        ),
        HermesLatencyExperiment(
            "Hermes RTT vs. Uthreads vs. Loads (14 cores), exponential",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[20, 100, 200, 300, 400],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=hermes_loads,
            always_save=True,
            per_app=True,
        ),
        HermesLatencyExperiment(
            "Hermes RTT vs. Load (Prefetching)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1],
            nb_uthreads=[2],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=throughput_loads,
            always_save=True,
        ),
         HermesLatencyExperiment(
            "Hermes RTT vs. Load (Constant, Uniform)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
            config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
                batch_work=True,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=hermes_loads,
            always_save=True,
            per_app=True,
        ),
        HermesLatencyExperiment(
            "Hermes RTT vs. Load (Exponential, Poisson)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=hermes_less_loads,
            always_save=True,
            per_app=True,
            distribution="exponential",
            poisson=True
        ),
        HermesLatencyExperiment(
            "Hermes RTT vs. Load (Echo, Uniform, 100 Uthreads)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
                batch_work=True,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=hermes_loads + hermes_larger_loads,
            always_save=True,
            per_app=True,
        ),
        HermesLatencyExperiment(
            "Hermes RTT vs. Load (Small Constant, Uniform, 100 Uthreads)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
                batch_work=True,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=hermes_loads + hermes_larger_loads,
            always_save=True,
            per_app=True,
        ),
        HermesLatencyExperiment(
            "Hermes RTT vs. Load (Exponential, Uniform, 100 Uthreads)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
                batch_work=True,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=hermes_loads,
            always_save=True,
            per_app=True,
        ),
        HermesLatencyExperiment(
            "Hermes RTT vs. Load (Exponential, Uniform, 20 Uthreads)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
                batch_work=True,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[20],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=hermes_loads,
            always_save=True,
            per_app=True,
        ),
         HermesLatencyExperiment(
            "Hermes RTT vs. Load (Exponential, Uniform, 100 Pipes)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
                batch_work=True,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[20],
            nb_apps=[1],
            queues_per_uthread=[5],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=hermes_loads,
            always_save=True,
            per_app=True,
        ),
        HermesLatencyExperiment(
            "Hermes Throughput Scalability (20 Uthreads)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
                batch_work=True,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[1,2,3,4,5,6,7,8,9,10,11,12,13,14],
            nb_uthreads=[20],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=hermes_large_loads,
            always_save=True,
            per_app=True,
        ),
        HermesLatencyExperiment(
            "Hermes Runtime Efficiency (100 Uthreads, 14 Cores, Echo)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
                mpstat = True,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=hermes_small_loads,
            always_save=True,
            per_app=True,
        ),
        HermesLatencyExperiment(
            "Hermes Runtime Efficiency (100 Uthreads, 14 Cores, Constant)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
                mpstat = True,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=hermes_small_loads,
            always_save=True,
            per_app=True,
        ),
        HermesLatencyExperiment(
            "Hermes Runtime Efficiency Fast (100 Uthreads, 14 Cores, Constant)",
            iterations=1,
            base_save_name=data_dir / Path("enso_hist.csv"),
            dut=HermesEchoDut(
                dut_nic,
                config["devices"]["enso_dut_pcie"],
                config=config,
                log_file=dut_log_file,
                mpstat = True,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=hermes_loads,
            always_save=True,
            per_app=True,
        ),
    ]

    return experiments

async def set_remote_repos(
    dut_log_file: TextIO,
    pktgen_log_file: TextIO,
    config: dict[str, Any],
):
    with console.status("Setting up remote repos..."):
        hostname_paths = {
            config["hosts"]["dut"]: config["paths"]["dut_path"],
            config["hosts"]["pktgen"]: config["paths"]["pktgen_path"],
        }
        hostname_logs: dict[str, TextIO] = {
            config["hosts"]["dut"]: dut_log_file,
            config["hosts"]["pktgen"]: pktgen_log_file,
        }
        await update_remote_repos(hostname_paths, hostname_logs)
        await setup_remote_repos(hostname_paths, hostname_logs)


@click.command()
@click.argument("data_dir")
@click.option(
    "--load-bitstream/--no-load-bitstream",
    default=True,
    show_default=True,
    help="Enable/Disable FPGA bitstream reload.",
)
@click.option(
    "--filter",
    "-f",
    multiple=True,
    help="Filter experiments by name. Multiple filters are treated as OR.",
)
@click.option(
    "--iters",
    "-i",
    type=int,
    default=1,
    show_default=True,
    help="Number of iterations to run each experiment.",
)
@click.option(
    "--config-file",
    "-c",
    type=click.Path(exists=True),
    default="experiment_config.toml",
    show_default=True,
    help="Path to config file.",
)
@click.option(
    "--sync/--no-sync",
    default=True,
    show_default=True,
    help="Enable/Disable remote repos sync.",
)
@click.option(
    "--setup-only",
    is_flag=True,
    help="Only run setup but don't run experiments.",
    default=False,
    show_default=True,
)
def main(
    data_dir,
    load_bitstream,
    filter,
    iters,
    config_file,
    sync,
    setup_only,
):
    data_dir = Path(data_dir)

    data_dir.mkdir(parents=True, exist_ok=True)

    config = set_constants(config_file)

    dut_log_file = open(config["logs"]["dut_log"], "a")
    pktgen_log_file = open(config["logs"]["pktgen_log"], "a")

    if sync:
        asyncio.run(set_remote_repos(dut_log_file, pktgen_log_file, config))
        console.log("[green]Done setting up remote repos")
    else:
        console.log("[orange1]Skipping remote repos sync")

    if setup_only:
        return

    experiments = asyncio.run(
        hermes_experiments(
            data_dir,
            load_bitstream,
            iters,
            dut_log_file,
            pktgen_log_file,
            config,
        )
    )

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