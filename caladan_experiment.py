#!/usr/bin/env python3
"""Trimmed, robust driver for the six "RTT vs. Load" Caladan latency experiments.

This is the Caladan sibling of ``hermes_experiment.py`` and shares its
attach-only philosophy. Like that script, it:

  * never programs the FPGA bitstream (pktgen),
  * never starts the JTAG / system-console,
  * never runs ``sw_setup.sh`` / ``dut_setup``,
  * never syncs remote repos,
  * runs ONLY the six ``"Caladan RTT vs. Load (...)"`` experiments.

The only real differences from the Hermes driver are the workload endpoints:

  * The DUT runs Caladan instead of Hermes. Where Hermes launches
    ``shinkansen_sw`` + ``echo_event_prefetch``, Caladan launches
    ``iokerneld`` + ``loadgen`` (see ``CaladanEchoDut`` below).
  * On the EnsōGen side, Caladan's server is ``192.168.1.1``, so dest IPs must
    be ``192.168.1.<n>``. ``generate_synthetic_trace`` builds them as
    ``ip(192, 168, dst_octet3, dst_start)``, so it is passed ``--dst-octet3 1``
    (via ``EnsoGen(dst_octet3=1)``) plus a 4th-octet start of ``1`` (via
    ``dst_start=1``); Hermes leaves both at ``0`` (``192.168.0.0``). The pktgen
    NIC is at ``--pcie-addr 0000:17:00.0`` instead of Hermes' ``65:00.0``.

It assumes the DUT and pktgen machines are already brought up by hand
(Caladan built, pktgen bitstream loaded, hugepages mounted). It reuses the
generic latency experiment from ``experiment.py`` verbatim and only replaces
the DUT / NIC loaders with attach-only versions, mirroring
``hermes_experiment.py``'s structure.

Usage:
    python3 caladan_experiment.py <data_dir> [-c config.toml] [-f <name filter>]
"""

import asyncio
import re
import time
from pathlib import Path
from typing import Any, Optional, TextIO, Union

import click

from netexp.helpers import LocalHost, RemoteHost, get_host_from_hostname

from enso.ensogen import EnsoGen
from enso.enso_nic import EnsoNic
from set_constants import set_constants

# Reuse the heavy machinery from experiment.py unchanged. Importing the module
# only defines classes/constants (its CLI is guarded by ``__main__``), so there
# are no side effects. ``HermesLatencyExperiment`` is the generic RTT-vs-load
# latency experiment (its DUT-side downloads go through ``dut.get_hostname()``,
# so it works with any DUT); we alias it to its role name here.
from experiment import (
    console,
    MultiCoreDut,
    HermesLatencyExperiment as LatencyExperiment,
    ExperimentTracker,
    max_clock,
)

# Caladan saturates at a lower offered load than Hermes, so it gets its own
# throughput sweep (Gbps) rather than reusing ``hermes_loads``.
caladan_loads_gbps = [0.134, 0.268, 0.537, 0.672, 0.746, 0.79, 0.814, 0.84, 0.845]

caladan_loads = [load * 1_000_000_000 for load in caladan_loads_gbps]

# EnsōGen (packet generator) PCIe address for the Caladan setup. Unlike the
# Hermes runs -- which use config["devices"]["enso_pktgen_pcie"] (65:00.0) --
# the Caladan pktgen NIC is at 0000:17:00.0. Adjust here if the slot moves.
CALADAN_PKTGEN_PCIE = "0000:17:00.0"

# Best-effort (BE) antagonist, opt-in via ``--batch <worker_spec>``. Run
# colocated with loadgen under the same iokernel (antagonist.config uses
# ``runtime_priority be``), so the iokernel gives loadgen (LC) cores first and
# the antagonist gets the leftovers -- its throughput dips as LC load rises. It
# reports its own throughput once per second (apps/*/stress.cc reporter thread
# -> ``log_info("%f", ops/sec)``); we capture that log and attribute each sample
# to the load window it falls in (see the batch-rates helpers below).
BATCH_FAKEWORK = None               # worker_spec (arithmetic); None disables the antagonist
BATCH_BIN = "apps/netbench/stress"   # SyntheticWorkerFactory
BATCH_CONFIG = "antagonist.config"   # at the caladan root
BATCH_THREADS = 20
BATCH_N = 10


# ---------------------------------------------------------------------------
# Caladan DUT (attach-only): runs iokernel + loadgen over an existing SSH
# connection. It plays the same role as HermesEchoDut (shinkansen + echo) and
# is driven identically by the latency experiment -- start(), wait_ready(),
# warmup(), stop(). No batch antagonist, no burst: just the RTT-vs-load app.
#
# iokernel binds the DUT NIC (pcie_device_addr) itself, so -- unlike Hermes --
# there is no Ensō NIC to attach on the DUT.
# ---------------------------------------------------------------------------

class CaladanEchoDut(MultiCoreDut):
    def __init__(
        self,
        host: Union[LocalHost, RemoteHost],
        pcie_device_addr: str,
        config: dict[str, Any],
        cpu_clock: int = 0,
        caladan_path: Optional[str] = None,
        server_config: Optional[str] = None,
        lc_fakework: str = "nop",
        batch_fakework: Optional[str] = None,
        batch_log: Union[bool, TextIO] = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(cpu_clock, pcie_device_addr, config=config, **kwargs)

        self._host = host
        self.hostname = getattr(host, "host", str(host))
        self.caladan_path = caladan_path or config["paths"]["dut_caladan_path"]
        self.server_config = (
            server_config or f"{self.caladan_path}/server.config"
        )
        self.lc_fakework = lc_fakework

        self.iokernel_instance = None
        self.synthetic_instance = None

        # Best-effort antagonist (None = disabled). When set, start() launches
        # `stress` colocated with loadgen and captures its per-second throughput
        # log to batch_log_file; _stress_t0 is the wall-clock launch time used to
        # anchor the log's runtime-relative timestamps.
        self.batch_fakework = batch_fakework
        self.batch_log_file = batch_log
        self.batch_instance = None
        self._stress_t0 = None

        # When True, per-load dut.start()/dut.stop() calls from the engine become
        # no-ops so iokerneld + loadgen stay up across the whole sweep;
        # CaladanLatencyExperiment.run() sets/clears it and does the real
        # teardown. See start()/stop() below.
        self._keep_alive = False

        # The engine's own batch path (Hermes BATCH_RATE parsing) is unused --
        # Caladan collects antagonist throughput itself (see above / stop()).
        self.batch_work = False

    @property
    def host(self) -> Union[LocalHost, RemoteHost]:
        return self._host

    def get_hostname(self) -> str:
        return self.hostname

    def start(
        self, nb_cores: int = 1, nb_uthreads: int = 1, nb_apps: int = 1,
        queues_per_uthread: int = 1, application_id: int = 0,
        starting_core: int = 0,
    ) -> None:
        if (self.iokernel_instance is not None
                or self.synthetic_instance is not None):
            # Already running: idempotent so the engine's per-load dut.start()
            # after the first is a no-op (iokerneld + loadgen launch only once).
            return

        # iokernel: sudo <caladan>/iokerneld ias noht nobw nicpci <pcie>
        iokernel_cmd = (
            f"sudo {self.caladan_path}/iokerneld ias noht nobw"
            f" nicpci {self.pcie_device_addr}"
        )
        print("Running iokernel: ", iokernel_cmd)
        self.iokernel_instance = self._host.run_command(
            iokernel_cmd, pty=True, print_command=self.log_file,
        )
        self.iokernel_instance.watch(
            keyboard_int=self.stop,
            stdout=self.log_file,
            stderr=self.log_file,
            stop_pattern="running dataplane",
        )
        print("Ran iokernel")

        # loadgen spawner server. --runtime_stat makes it emit stats.csv /
        # iokernel_stats.csv on the DUT, which the experiment downloads.
        synthetic_cmd = (
            f"sudo {self.caladan_path}/apps/loadgen/target/release/loadgen"
            f" 192.168.1.1:80 --config {self.server_config}"
            f" --mode spawner-server --transport udp"
            f" --fakework {self.lc_fakework} --runtime_stat"
        )
        print("Running loadgen: ", synthetic_cmd)
        self.synthetic_instance = self._host.run_command(
            synthetic_cmd, pty=True, print_command=self.log_file,
        )
        self.synthetic_instance.watch(
            keyboard_int=self.stop,
            stdout=self.log_file,
            stderr=self.log_file,
            stop_pattern="192.168.1.1:80",
        )
        print("Ran loadgen")

        # Optional best-effort antagonist, colocated under the same iokernel.
        # _stress_t0 anchors its runtime-relative log timestamps to wall clock.
        if self.batch_fakework is not None:
            self._stress_t0 = time.time()
            batch_cmd = (
                f"sudo {self.caladan_path}/{BATCH_BIN}"
                f" {self.caladan_path}/{BATCH_CONFIG}"
                f" {BATCH_THREADS} {BATCH_N} {self.batch_fakework}"
            )
            print("Running batch antagonist: ", batch_cmd)
            self.batch_instance = self._host.run_command(
                batch_cmd, pty=True, print_command=self.batch_log_file,
            )
            self.batch_instance.watch(
                keyboard_int=self.stop,
                stdout=self.batch_log_file,
                stderr=self.batch_log_file,
                stop_pattern=r"created thread \d+",
            )
            if self.batch_instance.exit_status_ready():
                print("WARNING: batch antagonist has already exited!")
            else:
                print("Ran batch antagonist")

        time.sleep(2)
        if self.iokernel_instance.exit_status_ready():
            print("WARNING: iokernel has already exited!")
        if self.synthetic_instance.exit_status_ready():
            print("WARNING: loadgen has already exited!")

        self.running_nb_cores = nb_cores
        self.running_nb_uthreads = nb_uthreads
        self.running_nb_apps = nb_apps
        self.running_queues_per_uthread = queues_per_uthread
        self.running_application_id = application_id
        self.running_starting_core = starting_core

    def restart(self) -> None:
        if (self.iokernel_instance is None
                or self.synthetic_instance is None):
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
        if (self.iokernel_instance is None
                or self.synthetic_instance is None):
            raise RuntimeError("Program did not start")
        if self.iokernel_instance.exit_status_ready():
            raise RuntimeError("Iokernel terminated before experiment")
        if self.synthetic_instance.exit_status_ready():
            raise RuntimeError("loadgen terminated before experiment")

    def stop(self) -> None:
        if self._keep_alive:
            # Sweep in progress: keep iokerneld + loadgen running. The real
            # teardown happens once CaladanLatencyExperiment.run() clears the
            # flag and calls stop() from its finally.
            return

        if (self.synthetic_instance is None
                and self.iokernel_instance is None
                and self.batch_instance is None):
            return

        if self.batch_instance is not None:
            self.batch_instance.send(b"\x03")  # Ctrl+C.
            self.batch_instance.watch(
                stdout=self.batch_log_file, stderr=self.batch_log_file,
            )
            self.batch_instance = None

        if self.synthetic_instance is not None:
            self.synthetic_instance.send(b"\x03")  # Ctrl+C.
            self.synthetic_instance.watch(
                stdout=self.log_file, stderr=self.log_file,
            )
            self.synthetic_instance = None

        if self.iokernel_instance is not None:
            self.iokernel_instance.send(b"\x03")  # Ctrl+C.
            self.iokernel_instance.watch(
                stdout=self.log_file, stderr=self.log_file,
            )
            self.iokernel_instance = None

    def wait_stop(self) -> None:
        time.sleep(1)


# ---------------------------------------------------------------------------
# Attach-only loaders (no bitstream, no JTAG, no sw_setup).
# ---------------------------------------------------------------------------

async def load_dut_host_attach(
    dut_log_file: TextIO, config: dict[str, Any]
) -> Union[LocalHost, RemoteHost]:
    """Open a shell on the already-running Caladan DUT (no NIC load).

    Caladan's iokernel binds the DUT NIC itself, so -- unlike Hermes -- there
    is no Ensō NIC to attach. We only need an SSH connection to launch
    iokernel + loadgen. Reused across all six experiments.
    """
    with console.status("Connecting to Caladan DUT (no load)"):
        dut_host = get_host_from_hostname(config["hosts"]["dut"])
    console.log("[green]Connected to Caladan DUT")
    return dut_host


class WindowedEnsoGen(EnsoGen):
    """EnsoGen that records the wall-clock window of each *measurement* transmit,
    keyed by offered load.

    The engine calls ``start(load, nb_pkts, distribution=<dist>)`` for the
    measured run and ``start(load, nb_pkts)`` (distribution="") for warmup. We
    stamp only the measured windows so a colocated best-effort antagonist's
    per-second throughput can be attributed to each load point.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.measurement_windows: list = []   # [(load, w_start, w_stop)]
        self._cur = None

    def reset_windows(self) -> None:
        self.measurement_windows = []
        self._cur = None

    def start(self, throughput, nb_pkts, distribution="", **kwargs) -> None:
        # Warmup passes distribution="" (Dut.warmup); the measured run passes it.
        self._cur = (throughput, time.time()) if distribution != "" else None
        super().start(throughput, nb_pkts, distribution=distribution, **kwargs)

    def wait_transmission_done(self) -> None:
        try:
            super().wait_transmission_done()
        finally:
            if self._cur is not None:
                load, w_start = self._cur
                self.measurement_windows.append((load, w_start, time.time()))
                self._cur = None


async def load_pktgen_attach(
    pktgen_log_file: TextIO, config: dict[str, Any]
) -> EnsoGen:
    """Attach to an already-loaded pktgen NIC without touching JTAG or software."""
    with console.status("Attaching to pktgen NIC (no load)"):
        pktgen_nic = EnsoNic(
            config["devices"]["enso_pktgen_fpga_id"],
            config["paths"]["pktgen_enso_path"],
            host_name=config["hosts"]["pktgen"],
            verbose=False,
            log_file=pktgen_log_file,
            load_bitstream=False,
            skip_config=True,
            setup_sw=False,
        )
        # EnsōGen knobs that differ from Hermes for the Caladan setup. Caladan's
        # server is 192.168.1.1, so dest IPs must be 192.168.1.<n> -- built by
        # generate_synthetic_trace as ip(192, 168, dst_octet3, dst_start):
        #   * dst_octet3=1 -> --dst-octet3 1 (3rd octet; Hermes leaves it at 0).
        #   * dst_start=1  -> 4th-octet start of 1 (Hermes starts at .0).
        #   * pcie_addr    -> --pcie-addr 0000:17:00.0 (Caladan pktgen NIC),
        #     instead of Hermes' config["devices"]["enso_pktgen_pcie"] (65:00.0).
        pktgen = WindowedEnsoGen(
            pktgen_nic,
            pcie_addr=CALADAN_PKTGEN_PCIE,
            log_file=pktgen_log_file,
            timestamp_offset=50,  # emits `--timestamp-offset 50`; without it the
                                  # RTT return path breaks and RX stays 0 (matches
                                  # the old OctetEnsoGen + the working manual cmd).
            dst_start=1,
            dst_octet3=1,
        )
    console.log("[green]Attached to pktgen NIC")
    return pktgen


# ---------------------------------------------------------------------------
# The six "RTT vs. Load" experiments (mirrors hermes_experiment.py, using the
# attach-only Caladan DUT / pktgen).
# ---------------------------------------------------------------------------

def _exp_base(data_dir: Path, filename: str, subdir: str = None) -> Path:
    """Return an experiment's base_save_name, isolated in its own subfolder.

    Every output file for an experiment is a sibling of base_save_name -- the
    framework derives per-load histograms (`base.with_stem(...)`), the
    throughput CSV, and the per-load stats files from it -- so nesting
    base_save_name under `data_dir/<subdir>/` puts the whole experiment in one
    folder. That keeps distinct experiments separated on disk and lets
    `print_latencies.py <data_dir>` report each on its own. `subdir` defaults
    to the filename stem.
    """
    out_dir = data_dir / (subdir or Path(filename).stem)
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir / filename


# ---------------------------------------------------------------------------
# Best-effort antagonist throughput: parse `stress`'s per-second log and
# attribute each sample to the load window it falls in.
# ---------------------------------------------------------------------------

BATCH_RATES_HEADER = (
    "load,batch_avg,batch_dip_avg,batch_min,batch_max,dip_secs,total_secs\n"
)

# Matches a stress rate line, e.g. `[147.101670] CPU 02| <5> 31697013.861041`:
# leading `[<offset_s>]`, then the Caladan `CPU NN| <lvl> ` prefix, then a bare
# float payload anchored to end-of-line. Non-sample lines (banners, the
# `command:` header, pre-clock lines) don't have a bare-float payload -> no match.
_BATCH_LINE_RE = re.compile(
    r"\[\s*(?P<offset>[\d.]+)\]\s+CPU\s+\d+\|\s+<\d+>\s+(?P<rate>[-+\d.eE]+)\s*$"
)


def _parse_batch_samples(log_path: Path) -> list:
    """Return [(runtime_offset_s, rate)] for each stress sample line.

    The trailing float is the per-second rate; the leading `[...]` is a
    runtime-relative (not wall-clock) timestamp in seconds.
    """
    samples: list = []
    if not log_path.exists():
        return samples
    with open(log_path) as f:
        for line in f:
            m = _BATCH_LINE_RE.search(line)
            if m:
                samples.append(
                    (float(m.group("offset")), float(m.group("rate"))))
    return samples


def _write_batch_rates_csv(log_path: Path, windows: list, t0: float,
                           out_csv: Path, quiet: bool = False) -> None:
    """Write one batch-throughput row per measured load.

    ``windows`` is ``[(load, w_start, w_stop)]`` in wall-clock seconds (from the
    pktgen); ``t0`` is the wall-clock time the antagonist started, so a sample's
    wall-clock time is ``t0 + offset``. Within a measurement window the LC is
    active throughout, so the mean of the in-window samples is the under-load BE
    rate; it is written to ``batch_dip_avg`` (what ``print_latencies.py`` reads).
    """
    samples = _parse_batch_samples(log_path)
    with open(out_csv, "w") as f:
        f.write(BATCH_RATES_HEADER)
        for load, w_start, w_stop in windows:
            rates = [r for (o, r) in samples if w_start <= t0 + o <= w_stop]
            if rates:
                avg, lo, hi, n = (sum(rates) / len(rates), min(rates),
                                  max(rates), len(rates))
            else:
                avg = lo = hi = float("nan")
                n = 0
            f.write(f"{load},{avg},{avg},{lo},{hi},{n},{n}\n")
    if not quiet:
        print(f"Wrote batch rates for {len(windows)} load(s) to {out_csv}")


class CaladanLatencyExperiment(LatencyExperiment):
    """Caladan-specific RTT-vs-load experiment.

    Reuses the generic engine (HermesLatencyExperiment) but pins the pktgen
    destination count to ONE. Caladan's loadgen is a single spawner server on
    one IP (192.168.1.1:80), whereas the base run() carries the Hermes/Enso
    assumption that each uthread is its own destination queue
    (``nb_dst = queues_per_uthread * nb_uthreads``). Leaving that default in
    place makes generate_synthetic_trace spread packets across
    192.168.1.1..N -- only .1 is answered, the rest are black-holed, and RX
    collapses. Forcing ``nb_src=nb_dst=1`` here bakes the single-destination
    semantics into the experiment so a stray ``nb_uthreads > 1`` can't silently
    reintroduce the flood.
    """

    def __init__(self, *args: Any, pktgen_args: Optional[dict] = None,
                 **kwargs: Any) -> None:
        # Our values win over any caller-supplied ones: Caladan is always 1 dst.
        pktgen_args = {**(pktgen_args or {}), "nb_src": 1, "nb_dst": 1}
        super().__init__(*args, pktgen_args=pktgen_args, **kwargs)
        # Best-effort antagonist is enabled iff the DUT carries a batch_fakework.
        # Its per-second throughput log lives next to the histograms as
        # <base>-batch.log; open it and hand the handle to the DUT (start()
        # writes stress's output there; run()'s finally parses it).
        self.batch_log_path = None
        if getattr(self.dut, "batch_fakework", None):
            base = self.base_save_name
            self.batch_log_path = base.with_name(base.stem + "-batch.log")
            self.dut.batch_log_file = open(
                self.batch_log_path, "w", buffering=1)

    def run(self, step_progress, current_iter: int) -> None:
        """Keep iokerneld + loadgen persistent across the whole load sweep.

        The generic engine starts/stops the DUT per load point; here we hold it
        up for the entire sweep (mirroring the Caladan client driving a single
        persistent spawner-server) and tear it down exactly once at the end --
        including on saturation-break, exceptions, or Ctrl+C.
        """
        self.pktgen.reset_windows()   # fresh per-load measurement windows
        self.dut._keep_alive = True   # per-load dut.start()/stop() become no-ops
        try:
            super().run(step_progress, current_iter)
        finally:
            self.dut._keep_alive = False
            self.dut.stop()           # single real teardown (drains batch.log)
            self._write_batch_rates()

    def _write_batch_rates(self, quiet: bool = False) -> None:
        """Attribute the antagonist's per-second samples to each load's
        measurement window and write ``<base>-batch_rates.csv``. No-op unless a
        batch antagonist ran.

        The base engine's ``run()`` calls this after every load (``quiet=True``)
        and once at the end (``quiet=False``); ``quiet`` suppresses the per-load
        "Wrote batch rates" line so it doesn't spam the progress display."""
        if self.batch_log_path is None or self.dut._stress_t0 is None:
            return
        if self.dut.batch_log_file:
            self.dut.batch_log_file.flush()
        base = self.base_save_name
        out_csv = base.with_name(base.stem + "-batch_rates" + base.suffix)
        _write_batch_rates_csv(
            self.batch_log_path, self.pktgen.measurement_windows,
            self.dut._stress_t0, out_csv, quiet=quiet)


async def build_rtt_experiments(
    data_dir: Path,
    dut_log_file: TextIO,
    pktgen_log_file: TextIO,
    config: dict[str, Any],
) -> list:
    dut_host = await load_dut_host_attach(dut_log_file, config)
    pktgen = await load_pktgen_attach(pktgen_log_file, config)

    def _dut(batch_fakework: Optional[str] = None) -> CaladanEchoDut:
        # A fresh DUT wrapper per experiment (mirrors hermes_experiment.py),
        # all sharing the one attach-only SSH connection. Pass batch_fakework to
        # colocate a best-effort `stress` antagonist (like Hermes' batch_work);
        # the experiment then opens its own <base>-batch.log and attaches it to
        # this DUT (in CaladanLatencyExperiment.__init__).
        return CaladanEchoDut(
            dut_host,
            config["devices"]["caladan_dut_pcie"],
            config=config,
            log_file=dut_log_file,
            batch_fakework=batch_fakework,
        )

    experiments = [
        CaladanLatencyExperiment(
            "Caladan RTT vs. Load (Constant, Uniform)",
            iterations=1,
            base_save_name=_exp_base(data_dir, "caladan_hist_constant_uniform.csv"),
            dut=_dut(batch_fakework=BATCH_FAKEWORK),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[1],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=caladan_loads,
            always_save=True,
            per_app=True,
            distribution="constant",
        ),
        CaladanLatencyExperiment(
            "Caladan RTT vs. Load (Constant, Poisson)",
            iterations=1,
            base_save_name=_exp_base(data_dir, "caladan_hist_constant_poisson.csv"),
            dut=_dut(batch_fakework=BATCH_FAKEWORK),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[1],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=caladan_loads,
            always_save=True,
            per_app=True,
            poisson=True,
            distribution="constant",
        ),
        CaladanLatencyExperiment(
            "Caladan RTT vs. Load (Exponential, Uniform)",
            iterations=1,
            base_save_name=_exp_base(data_dir, "caladan_hist_exponential_uniform.csv"),
            dut=_dut(batch_fakework=BATCH_FAKEWORK),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[1],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=caladan_loads,
            always_save=True,
            per_app=True,
            distribution="exponential",
        ),
        CaladanLatencyExperiment(
            "Caladan RTT vs. Load (Exponential, Poisson)",
            iterations=1,
            base_save_name=_exp_base(data_dir, "caladan_hist_exponential_poisson.csv"),
            dut=_dut(batch_fakework=BATCH_FAKEWORK),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[1],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=caladan_loads,
            always_save=True,
            per_app=True,
            distribution="exponential",
            poisson=True,
        ),
        CaladanLatencyExperiment(
            "Caladan RTT vs. Load (Bimodal, Uniform)",
            iterations=1,
            base_save_name=_exp_base(data_dir, "caladan_hist_bimodal_uniform.csv"),
            dut=_dut(batch_fakework=BATCH_FAKEWORK),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[1],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=caladan_loads,
            always_save=True,
            per_app=True,
            distribution="bimodal",
        ),
        CaladanLatencyExperiment(
            "Caladan RTT vs. Load (Bimodal, Poisson)",
            iterations=1,
            base_save_name=_exp_base(data_dir, "caladan_hist_bimodal_poisson.csv"),
            dut=_dut(batch_fakework=BATCH_FAKEWORK),
            pktgen=pktgen,
            pkt_sizes=[64],
            nb_cores=[14],
            nb_uthreads=[1],
            nb_apps=[1],
            queues_per_uthread=[1],
            cpu_clocks=[max_clock],
            ddio_ways=[config["extra"]["default_nb_ddio_ways"]],
            throughput_loads=caladan_loads,
            always_save=True,
            per_app=True,
            distribution="bimodal",
            poisson=True,
        ),
    ]

    return experiments


@click.command()
@click.argument("data_dir")
@click.option(
    "--config-file",
    "-c",
    type=click.Path(exists=True),
    default="experiment_config.toml",
    show_default=True,
    help="Path to config file.",
)
@click.option(
    "--filter",
    "-f",
    multiple=True,
    help="Filter experiments by name. Multiple filters are treated as OR.",
)
def main(data_dir, config_file, filter):
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)

    config = set_constants(config_file)

    dut_log_file = open(config["logs"]["dut_log"], "a")
    pktgen_log_file = open(config["logs"]["pktgen_log"], "a")

    console.log(
        "[orange1]Attach-only mode: no bitstream load, no JTAG, no sw_setup, "
        "no remote sync."
    )

    experiments = asyncio.run(
        build_rtt_experiments(data_dir, dut_log_file, pktgen_log_file, config)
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
