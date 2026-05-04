#!/usr/bin/env python3
"""Caladan latency experiments using EnsōGen as the packet generator."""

import asyncio
import sys
import time

from pathlib import Path
from typing import Any, Optional, TextIO, Union

import click

from rich.console import Console

from netexp.helpers import (
    LocalHost,
    RemoteHost,
    download_file,
    get_host_from_hostname,
)

# Use enso_hermes Python modules instead of enso
sys.path.insert(0, str(Path.home() / "Documents/summer25/enso_hermes/frontend"))

from enso.ensogen import EnsoGen, ETHERNET_OVERHEAD, throughput_to_rate_frac
from enso.enso_nic import EnsoNic
from enso.consts import FPGA_RATELIMIT_CLOCK

from set_constants import set_constants

# Shared classes and constants from the Hermes experiment file.
from experiment import (
    console,
    update_remote_repos,
    set_ddio_ways,
    Dut,
    MultiCoreDut,
    Experiment,
    LatencyExperiment,
    ExperimentTracker,
    max_clock,
    hermes_loads,
    hermes_loads_gbps,
    hermes_less_loads,
    hermes_larger_loads,
    hermes_small_loads,
    hermes_large_loads,
)

caladan_loads_gbps = [0.134, 0.268, 0.537, 0.672, 0.746, 0.79, 0.814, 0.84, 0.85, 0.86, 0.87, 0.88,0.896]
caladan_loads = [load * 1_000_000_000 for load in caladan_loads_gbps]

DUT_CPU_FREQ_MHZ = 3095  # DUT CPU frequency in MHz (cycles per µs)

caladan_service_times_us = [1, 2, 5, 10, 20]


# ---------------------------------------------------------------------------
# Caladan DUT
# ---------------------------------------------------------------------------

class CaladanEchoDut(MultiCoreDut):
    def __init__(
        self,
        iokernel_host: Union[LocalHost, RemoteHost],
        synthetic_host: Union[LocalHost, RemoteHost],
        pcie_device_addr: str,
        config: dict[str, Any],
        cpu_clock: int = 0,
        caladan_path: Optional[str] = None,
        server_config: Optional[str] = None,
        lc_fakework: str = "nop",
        batch_fakework: Optional[str] = None,
        iokernel_log: Union[bool, TextIO] = False,
        synthetic_log: Union[bool, TextIO] = False,
        batch_log: Union[bool, TextIO] = False,
        batch_log_dir: Optional[Path] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(cpu_clock, pcie_device_addr, config=config, **kwargs)

        self.iokernel_host = iokernel_host
        self.synthetic_host = synthetic_host
        self.hostname = getattr(iokernel_host, 'host', str(iokernel_host))
        self.caladan_path = caladan_path or config["paths"]["dut_caladan_path"]
        self.server_config = server_config or f"{self.caladan_path}/server.config"
        self.lc_fakework = lc_fakework
        self.batch_fakework = batch_fakework

        self.iokernel_instance = None
        self.synthetic_instance = None
        self.batch_instance = None

        self.iokernel_log_file = iokernel_log
        self.runtime_log_file = synthetic_log
        # When batch_log_dir is set, start() opens a fresh per-phase log there
        # (named batch_phase_NNNN.log) and stop() closes it. Otherwise
        # self.batch_log_file is whatever the caller passed via batch_log
        # (typically False) and is reused across phases.
        self.batch_log_dir = batch_log_dir
        self.batch_log_file = batch_log
        self.batch_phase_idx = 0

    @property
    def host(self) -> Union[LocalHost, RemoteHost]:
        return self.iokernel_host

    def get_hostname(self) -> str:
        return self.hostname

    def start(
        self, nb_cores: int = 1, nb_uthreads: int = 1, nb_apps: int = 1,
        queues_per_uthread: int = 1, application_id: int = 0,
        starting_core: int = 0,
    ) -> None:
        if self.iokernel_instance is not None or self.synthetic_instance is not None:
            raise RuntimeError("Caladan already running")

        print(f"Starting Caladan on {self.hostname}...")

        # Start iokernel.
        iokernel_cmd = (
            f"sudo {self.caladan_path}/iokerneld ias noht nobw"
            f" nicpci 0000:17:00.0"
        )
        print(f"\n== Starting iokernel: {iokernel_cmd}")

        self.iokernel_instance = self.iokernel_host.run_command(
            iokernel_cmd, pty=True, print_command=self.iokernel_log_file,
        )
        self.iokernel_instance.watch(
            keyboard_int=self.stop,
            stdout=self.iokernel_log_file,
            stderr=self.iokernel_log_file,
            stop_pattern="running dataplane",
        )
        print("Iokernel started")

        # Start loadgen spawner server.
        synthetic_cmd = (
            f"sudo {self.caladan_path}/apps/loadgen/target/release/loadgen"
            f" 192.168.1.1:80 --config {self.server_config}"
            f" --mode spawner-server --transport udp"
            f" --num-spawners {nb_uthreads} --fakework {self.lc_fakework} --runtime_stat"
        )
        print(f"\n== Starting synthetic: {synthetic_cmd}")

        self.synthetic_instance = self.synthetic_host.run_command(
            synthetic_cmd, pty=True, print_command=self.runtime_log_file,
        )
        self.synthetic_instance.watch(
            keyboard_int=self.stop,
            stdout=self.runtime_log_file,
            stderr=self.runtime_log_file,
            stop_pattern="running spawner server",
        )
        print("Synthetic app started")

        # Optionally start batch antagonist (best-effort).
        if self.batch_fakework is not None:
            if self.batch_log_dir is not None:
                log_path = (self.batch_log_dir
                            / f"batch_phase_{self.batch_phase_idx:04d}.log")
                self.batch_log_file = open(log_path, "w", buffering=1)

            batch_cmd = (
                f"sudo {self.caladan_path}/apps/bench/stress"
                f" {self.caladan_path}/antagonist.config"
                f" 14 100000 {self.batch_fakework}"
            )
            print(f"\n== Starting batch: {batch_cmd}")

            self.batch_instance = self.iokernel_host.run_command(
                batch_cmd, pty=True, print_command=self.batch_log_file,
            )
            self.batch_phase_idx += 1
            time.sleep(1)
            if self.batch_instance.exit_status_ready():
                print("WARNING: batch app has already exited!")
            else:
                print("Batch app started")

        time.sleep(2)

        if self.iokernel_instance.exit_status_ready():
            print("WARNING: iokernel has already exited!")
        if self.synthetic_instance.exit_status_ready():
            print("WARNING: synthetic app has already exited!")

        self.running_nb_cores = nb_cores
        self.running_nb_uthreads = nb_uthreads
        self.running_queues_per_uthread = queues_per_uthread
        self.running_application_id = application_id
        self.running_starting_core = starting_core
        self.running_nb_apps = nb_apps

    def restart(self) -> None:
        if self.iokernel_instance is None or self.synthetic_instance is None:
            raise RuntimeError("DUT not running")
        self.stop()
        self.wait_stop()
        self.start(
            self.running_nb_cores,
            self.running_nb_uthreads,
            self.running_nb_apps,
            self.running_queues_per_uthread,
            self.running_application_id,
            self.running_starting_core,
        )
        self.wait_ready()

    def wait_ready(self) -> None:
        if self.iokernel_instance is None:
            raise RuntimeError("Program did not start")
        if self.iokernel_instance.exit_status_ready():
            raise RuntimeError("Iokernel terminated before experiment")
        if self.synthetic_instance.exit_status_ready():
            raise RuntimeError("Synthetic app terminated before experiment")

    def stop(self) -> None:
        if (self.synthetic_instance is None
                and self.iokernel_instance is None
                and self.batch_instance is None):
            return

        if self.batch_instance is not None:
            print("Stopping batch app")
            self.batch_instance.send(b"\x03")
            self.batch_instance.watch(
                stdout=self.batch_log_file, stderr=self.batch_log_file,
            )
            self.batch_instance = None
            if (self.batch_log_dir is not None
                    and hasattr(self.batch_log_file, "close")):
                self.batch_log_file.close()
                self.batch_log_file = False

        if self.synthetic_instance is not None:
            print("Stopping synthetic app")
            self.synthetic_instance.send(b"\x03")
            self.synthetic_instance.watch(
                stdout=self.runtime_log_file, stderr=self.runtime_log_file,
            )
            self.synthetic_instance = None

        if self.iokernel_instance is not None:
            print("Stopping iokernel")
            self.iokernel_instance.send(b"\x03")
            self.iokernel_instance.watch(
                stdout=self.iokernel_log_file, stderr=self.iokernel_log_file,
            )
            self.iokernel_instance = None

    def wait_stop(self) -> None:
        time.sleep(1)


# ---------------------------------------------------------------------------
# Batch-throughput post-processing helpers
# ---------------------------------------------------------------------------

def _parse_batch_log(path: Path) -> list[int]:
    """Read one per-phase stress log and return cumulative ops samples.

    Caladan's `logk` (base/log.c) prefixes every `log_info` line with
    `[<runtime>] CPU NN| <level> ` -- the prefix ends with "> " after the
    severity digit. We strip everything up to the last "> " and parse the
    payload as a single integer (cumulative ops total since stress started).
    Lines without numeric payload (the framework's `command: ...` header,
    stderr, runtime init messages) are skipped.

    The 1-second cadence (`rt::Sleep(rt::kSeconds)` in stress.cc) is implicit:
    samples[i+1] - samples[i] is the ops-per-second rate over interval i.
    """
    samples: list[int] = []
    if not path.exists():
        return samples
    with open(path) as f:
        for line in f:
            idx = line.rfind("> ")
            payload = line[idx + 2:] if idx >= 0 else line
            tokens = payload.strip().split()
            if not tokens:
                continue
            try:
                samples.append(int(tokens[0]))
            except ValueError:
                continue
    return samples


BATCH_STATS_HEADER = (
    "phase_idx,load,batch_avg,batch_dip_avg,batch_min,batch_max,"
    "dip_secs,total_secs\n"
)


def _phase_stats(path: Path) -> dict:
    """Compute per-phase batch stats from one stress log.

    Stress emits one cumulative-ops integer per second. The 1-second cadence
    is implicit, so per-interval ops/sec = `samples[i+1] - samples[i]`. While
    LC measurement is inactive, BE saturates the cores; once ensogen begins
    transmitting, iokernel reallocates cores away from BE and BE's rate drops.
    This shows up as a clear dip in per-interval rate. We detect it: any
    interval whose rate falls below the midpoint of [min, max] is "in dip".
    `dip_avg` is the cumulative-counter difference across the contiguous dip
    span divided by the number of in-dip intervals (= seconds). Falls back to
    NaN when no dip is detectable; min, max, avg are still populated when at
    least 2 samples exist.

    Returns: {avg, dip_avg, min, max, dip_secs, total_secs}.
    """
    out = {
        "avg": float("nan"),
        "dip_avg": float("nan"),
        "min": float("nan"),
        "max": float("nan"),
        "dip_secs": 0,
        "total_secs": 0,
    }
    samples = _parse_batch_log(path)
    if len(samples) < 2:
        return out

    out["total_secs"] = len(samples) - 1
    out["avg"] = (samples[-1] - samples[0]) / out["total_secs"]

    # Per-interval ops/sec (cadence = 1s, so cumulative diff IS the rate).
    rates = [samples[i + 1] - samples[i] for i in range(len(samples) - 1)]
    if not rates:
        return out

    out["min"] = min(rates)
    out["max"] = max(rates)

    if (len(rates) < 3 or out["max"] <= 0
            or (out["max"] - out["min"]) < 0.05 * out["max"]):
        return out  # no clear dip

    threshold = (out["min"] + out["max"]) / 2.0
    dip_indices = [i for i, r in enumerate(rates) if r < threshold]
    if len(dip_indices) < 2:
        return out

    dip_n = dip_indices[-1] + 1 - dip_indices[0]
    if dip_n > 0:
        dip_start = samples[dip_indices[0]]
        dip_end = samples[dip_indices[-1] + 1]
        out["dip_avg"] = (dip_end - dip_start) / dip_n
        out["dip_secs"] = dip_n
    return out


def _write_batch_stats_csv(
    throughput_csv_path: Path,
    batch_csv_path: Path,
    batch_log_dir: Path,
    start_idx: int,
    end_idx: int,
) -> None:
    """Write one row of batch stats per phase log in [start_idx, end_idx)
    to a sibling *-batch.csv file. Reads load values from the corresponding
    new rows in throughput_csv_path. Appends to batch_csv_path (creates with
    header if absent).
    """
    n_new = end_idx - start_idx
    if n_new <= 0:
        return
    if not throughput_csv_path.exists():
        return

    with open(throughput_csv_path) as f:
        thr_lines = f.readlines()
    if len(thr_lines) < 1 + n_new:
        return  # parent didn't append the expected rows; bail

    new_thr_rows = thr_lines[-n_new:]

    if not batch_csv_path.exists():
        with open(batch_csv_path, "w") as f:
            f.write(BATCH_STATS_HEADER)

    with open(batch_csv_path, "a") as f:
        for offset, thr_row in enumerate(new_thr_rows):
            phase_idx = start_idx + offset
            cols = thr_row.rstrip("\n").split(",")
            load = cols[7] if len(cols) > 7 else ""
            log_path = batch_log_dir / f"batch_phase_{phase_idx:04d}.log"
            s = _phase_stats(log_path)
            print(
                f"  {log_path.name}: avg={s['avg']:.1f}, "
                f"dip_avg={s['dip_avg']:.1f}, "
                f"min={s['min']:.1f}, max={s['max']:.1f} "
                f"({s['dip_secs']:.1f}s dip / {s['total_secs']:.1f}s total)"
            )
            f.write(
                f"{phase_idx},{load},{s['avg']},{s['dip_avg']},"
                f"{s['min']},{s['max']},{s['dip_secs']},{s['total_secs']}\n"
            )


# ---------------------------------------------------------------------------
# Caladan Latency Experiment
# ---------------------------------------------------------------------------

class CaladanLatencyExperiment(LatencyExperiment):
    THROUGHPUT_HEADER = (
        "pkt_size,nb_cores,queues_per_uthread,cpu_clock,ddio_ways,"
        "nb_uthreads,nb_apps,load,throughput\n"
    )

    def __init__(self, *args, dry_run: bool = False,
                 service_times_us: Optional[list[float]] = None,
                 pktgen_cycles: int = 0,
                 batch_log_dir: Optional[Path] = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.dry_run = dry_run
        self.service_times_us = service_times_us or [0]
        self.pktgen_cycles = pktgen_cycles
        self.batch_log_dir = batch_log_dir

    def run(self, step_progress, current_iter: int) -> None:
        if self.dry_run:
            self._dry_run()
            return

        og_base = self.base_save_name
        self.pktgen.cycles = self.pktgen_cycles
        for st_us in self.service_times_us:
            self.pktgen.mean_service_us = st_us if st_us > 0 else 0

            if st_us > 0:
                self.base_save_name = og_base.with_stem(
                    f"{og_base.stem}_{st_us}us")
            else:
                self.base_save_name = og_base

            # Ensure throughput CSV exists for this service time.
            if not self.base_save_name.exists():
                with open(self.base_save_name, "w") as f:
                    f.write(self.THROUGHPUT_HEADER)

            phase_start_idx = getattr(self.dut, "batch_phase_idx", 0)
            super().run(step_progress, current_iter)
            phase_end_idx = getattr(self.dut, "batch_phase_idx", 0)

            if (self.batch_log_dir is not None
                    and phase_end_idx > phase_start_idx):
                batch_csv_path = self.base_save_name.with_name(
                    self.base_save_name.stem + "-batch"
                    + self.base_save_name.suffix)
                _write_batch_stats_csv(
                    self.base_save_name,
                    batch_csv_path,
                    self.batch_log_dir,
                    phase_start_idx,
                    phase_end_idx,
                )

        self.base_save_name = og_base
        self.pktgen.cycles = 0

    def _dry_run(self) -> None:
        import itertools

        config = self.dut.config
        dut = self.dut
        enso_path = config["paths"]["pktgen_enso_path"]
        pcie_addr = config["devices"]["enso_pktgen_pcie"]

        console.rule("[bold]DUT commands")
        dut_cmds = (
            f"  1. sudo {dut.caladan_path}/iokerneld ias noht nobw"
            f" nicpci 0000:17:00.0\n"
            f"  2. sudo {dut.caladan_path}/apps/loadgen/target/release/loadgen"
            f" 192.168.1.1:80 --config {dut.server_config}"
            f" --mode spawner-server --transport udp"
            f" --num-spawners {{nb_uthreads}} --fakework {dut.lc_fakework}"
        )
        if dut.batch_fakework is not None:
            dut_cmds += (
                f"\n  3. sudo {dut.caladan_path}/apps/bench/stress"
                f" {dut.caladan_path}/antagonist.config"
                f" 14 100000 {dut.batch_fakework}"
            )
        console.print(dut_cmds)

        console.rule(f"[bold]Pktgen (dist={self.distribution}, "
                     f"service_times={self.service_times_us}us)")
        console.print(
            f"  sudo {enso_path}/build/software/examples/ensogen"
            f" {{pcap}} {{rate_num}} {{rate_den}}"
            f" --count {{nb_pkts}} --save stats.csv"
            f" --pcie-addr {pcie_addr}"
            f" --timestamp-offset 50"
            f" --distribution {self.distribution}"
            f" --mean-service-us {{service_us}}"
            f" --rtt --rtt-hist hist.csv"
        )
        if self.poisson:
            console.print(" --poisson")

        console.rule("[bold]Experiment sweep")
        experiments = list(itertools.product(
            self.service_times_us,
            self.pkt_sizes, self.nb_cores, self.queues_per_uthread,
            self.cpu_clocks, self.ddio_ways, self.nb_uthreads, self.nb_apps,
        ))

        for (st_us, pkt_size, cores, q_per_uthread, cpu_clock, ddio_way,
             uthreads, apps) in experiments:
            console.print(
                f"\n  [bold]service={st_us}us cores={cores} uthreads={uthreads}"
                f" apps={apps} q/ut={q_per_uthread} clock={cpu_clock}"
                f" ddio={ddio_way}")

            pkt_size = self.pktgen_args.get("pkt_size", pkt_size)
            nb_src = self.pktgen_args.get("nb_src", 1)
            if self.per_app:
                nb_dst = self.pktgen_args.get("nb_dst", q_per_uthread * uthreads)
            else:
                nb_dst = self.pktgen_args.get("nb_dst", q_per_uthread)

            mean_pcap_size = pkt_size - 4  # minus FCS
            for load in self.throughput_loads:
                pps = load / ((pkt_size + 20) * 8)
                rate_frac = throughput_to_rate_frac(load, mean_pcap_size)
                nb_pkts = int(pps * self.target_duration)
                console.print(
                    f"    {load/1e9:.3f} Gbps  {pps:.0f} pps  "
                    f"num/den={rate_frac.numerator}/{rate_frac.denominator}  "
                    f"{nb_pkts} pkts  src={nb_src} dst={nb_dst}"
                )


# ---------------------------------------------------------------------------
# Caladan Burst Experiment
# ---------------------------------------------------------------------------

BURST_SCHEDULE = [
    # (duration_sec, rate_pps)
    (1, 100_000),
    (1, 5_000_000),
] * 5  # 10 intervals total


class CaladanBurstExperiment(Experiment):
    """Bursty workload experiment: alternating low/high rate intervals."""

    def __init__(
        self,
        name: str,
        base_save_name: Path,
        dut: "CaladanEchoDut",
        pktgen: Optional[EnsoGen],
        pkt_size: int = 64,
        nb_cores: int = 14,
        nb_uthreads: int = 100,
        service_time_us: float = 1,
        schedule: list[tuple[int, int]] = BURST_SCHEDULE,
        dry_run: bool = False,
    ) -> None:
        super().__init__(name, iterations=1)
        self.base_save_name = base_save_name
        self.dut = dut
        self.pktgen = pktgen
        self.pkt_size = pkt_size
        self.nb_cores = nb_cores
        self.nb_uthreads = nb_uthreads
        self.service_time_us = service_time_us
        self.schedule = schedule
        self.dry_run = dry_run

    def run(self, step_progress, current_iter: int) -> None:
        if self.dry_run:
            self._dry_run()
            return

        pkt_size = self.pkt_size
        max_rate = max(rate for _, rate in self.schedule)

        # Set service time.
        self.pktgen.mean_service_us = self.service_time_us

        # Generate pcap once at the max rate.
        self.pktgen.set_params(pkt_size, 100, 100, max_rate)

        # Start DUT (stays up across all intervals).
        self.dut.start(self.nb_cores, self.nb_uthreads, 1, 1)
        self.dut.wait_ready()

        # Short warmup at low rate.
        self.dut.warmup(self.pktgen, pkt_size, warmup_duration=3)

        og_rtt_hist = self.pktgen.rtt_hist
        self.pktgen.rtt_hist = True

        task_id = step_progress.add_task(self.name, total=len(self.schedule))

        for idx, (duration_sec, rate_pps) in enumerate(self.schedule):
            throughput = rate_pps * (pkt_size + ETHERNET_OVERHEAD) * 8
            nb_pkts = rate_pps * duration_sec
            rate_kpps = rate_pps // 1000

            step_progress.update(
                task_id,
                description=f"(interval {idx}: {rate_kpps}kpps)",
            )

            self.pktgen.clean_stats()
            self.pktgen.start(
                throughput, nb_pkts, distribution="constant",
            )

            try:
                self.pktgen.wait_transmission_done()
            except RuntimeError as e:
                if e.args[0] != "Error running EnsōGen":
                    raise
                print(f"  interval {idx} ({rate_kpps}kpps): "
                      f"DUT could not keep up, saving partial histogram")

            # Download histogram for this interval.
            stem = f"{self.base_save_name.stem}-interval{idx}_{rate_kpps}kpps"
            save_path = self.base_save_name.with_stem(stem)
            download_file(
                self.pktgen.nic.host_name,
                self.pktgen.hist_file,
                str(save_path),
                log_file=self.pktgen.log_file,
            )
            print(f"  Saved interval {idx} → {save_path.name}")

            step_progress.update(task_id, advance=1)

        self.dut.stop()
        self.dut.wait_stop()
        self.pktgen.rtt_hist = og_rtt_hist
        step_progress.update(task_id, visible=False)

    def _dry_run(self) -> None:
        config = self.dut.config
        enso_path = config["paths"]["pktgen_enso_path"]
        pcie_addr = config["devices"]["enso_pktgen_pcie"]

        console.rule(f"[bold]Burst Experiment: {self.name}")
        console.print(
            f"  service_time = {self.service_time_us}us"
            f"  pkt_size = {self.pkt_size}"
            f"  cores = {self.nb_cores}"
            f"  uthreads = {self.nb_uthreads}"
        )

        console.rule("[bold]Burst schedule")
        total_pkts = 0
        for idx, (duration_sec, rate_pps) in enumerate(self.schedule):
            throughput = rate_pps * (self.pkt_size + ETHERNET_OVERHEAD) * 8
            nb_pkts = rate_pps * duration_sec
            mean_pcap_size = self.pkt_size - 4
            rate_frac = throughput_to_rate_frac(throughput, mean_pcap_size)
            total_pkts += nb_pkts
            console.print(
                f"  interval {idx:2d}: {duration_sec}s @ "
                f"{rate_pps/1e6:.1f}Mpps  "
                f"({throughput/1e9:.3f} Gbps)  "
                f"num/den={rate_frac.numerator}/{rate_frac.denominator}  "
                f"{nb_pkts:,} pkts"
            )
        console.print(f"\n  Total: {total_pkts:,} packets")


# ---------------------------------------------------------------------------
# Pktgen loader (with Caladan-specific EnsoGen settings)
# ---------------------------------------------------------------------------

async def load_pktgen_caladan(
    pktgen_log_file: TextIO,
    load_bitstream: bool,
    skip_config: bool,
    fpga_id: str,
    pcie_addr: str,
    config: dict[str, Any],
    skip_setup: bool = False,
) -> EnsoGen:
    with console.status("Loading Pktgen NIC (Caladan)"):
        pktgen_nic = EnsoNic(
            fpga_id,
            config["paths"]["pktgen_enso_path"],
            host_name=config["hosts"]["pktgen"],
            verbose=False,
            log_file=pktgen_log_file,
            load_bitstream=load_bitstream,
            skip_config=skip_config,
            setup_sw=not skip_setup,
        )

        pktgen = EnsoGen(
            pktgen_nic,
            pcie_addr=pcie_addr,
            log_file=pktgen_log_file,
            timestamp_offset=50,
            dst_start=1,
        )

    console.log("[green]Done loading Pktgen NIC")
    return pktgen


# ---------------------------------------------------------------------------
# Remote repo setup (skip Enso setup on DUT for Caladan)
# ---------------------------------------------------------------------------

async def setup_remote_repos_caladan(
    hostname_paths: dict[str, str],
    hostname_logs: dict[str, TextIO],
    config: dict[str, Any],
) -> None:
    """Run setup script only on pktgen (Caladan DUT does not need Enso setup)."""

    async def run_setup(hostname: str, path: str, log: TextIO) -> None:
        if hostname == config["hosts"]["dut"]:
            print("Skipping Enso setup for DUT (using Caladan)")
            return

        host = get_host_from_hostname(hostname)
        host_setup = host.run_command(
            f"{path}/enso/setup.sh", source_bashrc=True,
        )
        host_setup.watch(stdout=log, stderr=log)
        if host_setup.recv_exit_status() != 0:
            raise RuntimeError(f"{hostname} setup failed.")
        del host

    setup_tasks = []
    for hostname, path in hostname_paths.items():
        setup_tasks.append(asyncio.create_task(
            run_setup(hostname, path, hostname_logs[hostname]),
        ))

    for task in setup_tasks:
        await task


async def set_remote_repos_caladan(
    dut_log_file: TextIO,
    pktgen_log_file: TextIO,
    config: dict[str, Any],
):
    with console.status("Setting up remote repos..."):
        hostname_paths = {
            config["hosts"]["dut"]: config["paths"]["dut_path"],
            config["hosts"]["pktgen"]: config["paths"]["pktgen_path"],
        }
        hostname_logs = {
            config["hosts"]["dut"]: dut_log_file,
            config["hosts"]["pktgen"]: pktgen_log_file,
        }
        await update_remote_repos(hostname_paths, hostname_logs)
        await setup_remote_repos_caladan(
            hostname_paths, hostname_logs, config)


# ---------------------------------------------------------------------------
# Experiment definitions
# ---------------------------------------------------------------------------

async def caladan_experiments(
    data_dir: Path,
    load_bitstream: bool,
    iterations: int,
    iokern_log_file: TextIO,
    runtime_log_file: TextIO,
    pktgen_log_file: TextIO,
    config: dict[str, Any],
    skip_pktgen_setup: bool = False,
    dry_run: bool = False,
) -> list[Experiment]:
    skip_config = not load_bitstream or skip_pktgen_setup

    if not dry_run:
        iokernel_host = get_host_from_hostname(config["hosts"]["dut"])
        synthetic_host = get_host_from_hostname(config["hosts"]["dut"])

        load_pktgen_task = asyncio.create_task(
            load_pktgen_caladan(
                pktgen_log_file,
                load_bitstream=not skip_pktgen_setup and load_bitstream,
                skip_config=skip_config,
                fpga_id=config["devices"]["enso_pktgen_fpga_id"],
                pcie_addr=config["devices"]["enso_pktgen_pcie"],
                config=config,
                skip_setup=skip_pktgen_setup,
            )
        )

        pktgen = await load_pktgen_task
        print("Done loading pktgen.")
    else:
        iokernel_host = None
        synthetic_host = None
        pktgen = None

    distributions = ["constant", "exponential", "bimodal"]
    experiments: list[Experiment] = []

    for dist in distributions:
        # Nop worker, varying avg service time (TODO: exponential impl incorrect)
        experiments.append(CaladanLatencyExperiment(
            f"Caladan RTT vs. Load: Nop ({dist.capitalize()})",
            iterations=1,
            base_save_name=data_dir / Path(f"caladan_hist_{dist}.csv"),
            dut=CaladanEchoDut(
                iokernel_host=iokernel_host,
                synthetic_host=synthetic_host,
                pcie_device_addr=config["devices"]["caladan_dut_pcie"],
                config=config,
                iokernel_log=iokern_log_file,
                synthetic_log=runtime_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=caladan_loads,
            always_save=True,
            per_app=True,
            pktgen_args={"nb_src": 100, "nb_dst": 100},
            distribution=dist,
            dry_run=dry_run,
            service_times_us=caladan_service_times_us,
        ))

        # StridedMem worker experiment (same loads, --cycles 1180 on pktgen).
        experiments.append(CaladanLatencyExperiment(
            f"Caladan RTT vs. Load: StridedMem ({dist.capitalize()})",
            iterations=1,
            base_save_name=data_dir / Path(f"caladan_hist_stridedmem_{dist}.csv"),
            dut=CaladanEchoDut(
                iokernel_host=iokernel_host,
                synthetic_host=synthetic_host,
                pcie_device_addr=config["devices"]["caladan_dut_pcie"],
                config=config,
                iokernel_log=iokern_log_file,
                synthetic_log=runtime_log_file,
                lc_fakework="stridedmem:1024:7",
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=caladan_loads,
            always_save=True,
            per_app=True,
            pktgen_args={"nb_src": 100, "nb_dst": 100},
            distribution=dist,
            dry_run=dry_run,
            pktgen_cycles=1180,
        ))

        # Poisson packet arrival
        # Fakework: LC = nop
        experiments.append(CaladanLatencyExperiment(
            f"Caladan RTT vs. Load: Nop ({dist.capitalize()}, Poisson)",
            iterations=1,
            base_save_name=data_dir / Path(f"caladan_hist_poisson_{dist}.csv"),
            dut=CaladanEchoDut(
                iokernel_host=iokernel_host,
                synthetic_host=synthetic_host,
                pcie_device_addr=config["devices"]["caladan_dut_pcie"],
                config=config,
                iokernel_log=iokern_log_file,
                synthetic_log=runtime_log_file,
            ),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[100],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=caladan_loads,
            always_save=True,
            per_app=True,
            pktgen_args={"nb_src": 100, "nb_dst": 100},
            distribution=dist,
            poisson=True,
            dry_run=dry_run,
            service_times_us=[10],
        ))


    # LC + BE batch antagonist 
    # Fakework: LC = nop (constant 10us), BE = sqrt on apps/bench/stress
    batch_log_dir = data_dir / f"batch_logs_constant"
    if not dry_run:
        batch_log_dir.mkdir(parents=True, exist_ok=True)
    experiments.append(CaladanLatencyExperiment(
        f"Caladan RTT vs. Load + Batch: Nop/Sqrt (Constant)",
        iterations=1,
        base_save_name=data_dir / Path(f"caladan_hist_batch_constant.csv"),
        dut=CaladanEchoDut(
            iokernel_host=iokernel_host,
            synthetic_host=synthetic_host,
            pcie_device_addr=config["devices"]["caladan_dut_pcie"],
            config=config,
            iokernel_log=iokern_log_file,
            synthetic_log=runtime_log_file,
            batch_fakework="sqrt",
            batch_log_dir=batch_log_dir,
        ),
        pktgen=pktgen,
        pkt_sizes=[64],
        nb_cores=[14],
        nb_uthreads=[100],
        nb_apps=[1],
        queues_per_uthread=[1],
        cpu_clocks=[max_clock],
        ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
        throughput_loads=caladan_loads,
        always_save=True,
        per_app=True,
        pktgen_args={"nb_src": 100, "nb_dst": 100},
        distribution="constant",
        dry_run=dry_run,
        service_times_us=[10],
        batch_log_dir=batch_log_dir,
    ))

    # Burst resilience experiment.
    experiments.append(CaladanBurstExperiment(
        "Caladan Burst Resilience (1us service)",
        base_save_name=data_dir / Path("caladan_burst.csv"),
        dut=CaladanEchoDut(
            iokernel_host=iokernel_host,
            synthetic_host=synthetic_host,
            pcie_device_addr=config["devices"]["caladan_dut_pcie"],
            config=config,
            iokernel_log=iokern_log_file,
            synthetic_log=runtime_log_file,
        ),
        pktgen=pktgen,
        dry_run=dry_run,
    ))

    return experiments


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

@click.command()
@click.argument("data_dir")
@click.option(
    "--load-bitstream/--no-load-bitstream",
    default=True, show_default=False,
    help="Enable/Disable FPGA bitstream reload.",
)
@click.option(
    "--filter", "-f", multiple=True,
    help="Filter experiments by name. Multiple filters are treated as OR.",
)
@click.option(
    "--iters", "-i", type=int, default=1, show_default=True,
    help="Number of iterations to run each experiment.",
)
@click.option(
    "--config-file", "-c",
    type=click.Path(exists=True),
    default="experiment_config.toml", show_default=True,
    help="Path to config file.",
)
@click.option(
    "--sync/--no-sync", default=False, show_default=True,
    help="Enable/Disable remote repos sync.",
)
@click.option(
    "--skip-pktgen-setup", is_flag=True, default=True, show_default=True,
    help="Skip bitstream loading, JTAG config, and sw_setup on pktgen.",
)
@click.option(
    "--dry-run", is_flag=True, default=False, show_default=True,
    help="Print commands that would be run without executing them.",
)
def main(
    data_dir,
    load_bitstream,
    filter,
    iters,
    config_file,
    sync,
    skip_pktgen_setup,
    dry_run,
):
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)

    config = set_constants(config_file)

    dut_log_file = open(config["logs"]["dut_log"], "a") if not dry_run else None
    pktgen_log_file = open(config["logs"]["pktgen_log"], "a") if not dry_run else None
    iokernel_log_file = open("iokernel.log", "w") if not dry_run else None
    runtime_log_file = open("runtime.log", "w") if not dry_run else None

    if sync and not dry_run:
        asyncio.run(
            set_remote_repos_caladan(dut_log_file, pktgen_log_file, config))
        console.log("[green]Done setting up remote repos")
    else:
        console.log("[orange1]Skipping remote repos sync")

    experiments = asyncio.run(
        caladan_experiments(
            data_dir,
            load_bitstream,
            iters,
            iokernel_log_file,
            runtime_log_file,
            pktgen_log_file,
            config,
            skip_pktgen_setup=skip_pktgen_setup,
            dry_run=dry_run,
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
