#!/usr/bin/env python3.9

import csv
import math
import statistics
import sys

from collections import defaultdict
from itertools import cycle
from pathlib import Path
from typing import Callable
from warnings import warn

import matplotlib as mpl
import matplotlib.pyplot as plt

import numpy as np

from pubplot import Document
from pubplot.document_classes import usenix

SYSTEM_NAME = 'FlexBuffers'

inches_per_pt = 1.0 / 72.27
golden_ratio = (1.0 + math.sqrt(5.0)) / 2.0
doc = Document(usenix)
width = doc.columnwidth
height = width / golden_ratio
width = width * inches_per_pt
height = height * inches_per_pt * 0.8
figsize = [width, height]

width_third = doc.textwidth / 3
height_third = width_third / golden_ratio
width_third = width_third * inches_per_pt
height_third = height_third * inches_per_pt
figsize_third = [width_third, height_third]

tight_layout_pad = 0.21
linewidth = 2
elinewidth = 0.5
capsize = 1
capthick = 0.5

hatch_list = ['////////', '-----', '+++++++', '|||||||']

palette = ["#2ca02c", "dodgerblue", "#ed7d31", "#a5a5a5"]

# This is "colorBlindness::PairedColor12Steps" from R.
# Check others here: https://r-charts.com/color-palettes/#discrete
palette = [
    "#19B2FF",
    "#2ca02c",  # "#32FF00",
    "#FF7F00",
    # "#FFFF32",
    "#654CFF",
    "#E51932",
    "#FFBF7F",
    "#FFFF99",
    "#B2FF8C",
    "#A5EDFF",
    "#CCBFFF"
    # "#FF99BF"
]


linestyle = [
    (0, (1, 0)),
    (0, (4, 1)),
    (0, (2, 0.5)),
    (0, (1, 0.5)),
    (0, (0.5, 0.5)),
    (0, (4, 0.5, 0.5, 0.5)),
    (0, (3, 1, 1, 1)),
    (0, (8, 1)),
    (0, (3, 1, 1, 1, 1, 1)),
    (0, (3, 1, 1, 1, 1, 1, 1, 1)),
]

# prop_cycle = mpl.cycler(color=palette)
prop_cycle = mpl.cycler(color=palette) + mpl.cycler(linestyle=linestyle)

style = {
    # Line styles.
    'axes.prop_cycle': prop_cycle,

    # Grid.
    'grid.linewidth': 0.2,
    'grid.alpha': 0.4,
    'axes.grid': True,
    'axes.axisbelow': True,

    'axes.linewidth': 0.2,

    # Ticks.
    'xtick.major.width': 0.2,
    'ytick.major.width': 0.2,
    'xtick.minor.width': 0.2,
    'ytick.minor.width': 0.2,

    # Font.
    # 'font.family': 'sans-serif',
    'font.family': 'Times New Roman',
    'font.size': doc.caption,
    'axes.labelsize': doc.caption,
    'legend.fontsize': doc.scriptsize,
    'xtick.labelsize': doc.scriptsize,
    'ytick.labelsize': doc.scriptsize,

    'patch.linewidth': 0.2,

    'figure.dpi': 1000,

    'text.usetex': True
}


# Apply style globally.
for k, v in style.items():
    mpl.rcParams[k] = v


def bar_plot(xlabel, ylabel, xtick_labels, data, fig_name, dest_dir,
             set_figsize=None, legend_kwargs=None, hide_legend=False,
             extra_ops=None, sec_y_scal_factor=None, sec_y_label=None,
             on_end=None):
    x = np.arange(len(xtick_labels))  # The xtick_labels locations.
    nb_catgs = len(data)
    bar_width = 0.7/nb_catgs  # The width of the bars.
    offset = bar_width * (1 - nb_catgs) / 2

    fig, ax = plt.subplots()

    # for d in data:
    for d, color, hatch in zip(data, cycle(palette), cycle(hatch_list)):
        ax.bar(x + offset, d['medians'], bar_width, yerr=d['errors'],
               label=d['label'], fill=False, hatch=hatch, edgecolor=color,
               error_kw=dict(elinewidth=elinewidth, capsize=capsize,
                             capthick=capthick))
        offset += bar_width

    if xlabel is not None:
        ax.set_xlabel(xlabel)
    if ylabel is not None:
        ax.set_ylabel(ylabel)
    ax.set_xticks(x)
    ax.set_xticklabels(xtick_labels)

    if set_figsize is None:
        set_figsize = figsize

    if sec_y_scal_factor is not None:
        ax2 = ax.twinx()
        min_lim, max_lim = ax.get_ylim()
        ax2.set_ylim(min_lim * sec_y_scal_factor, max_lim * sec_y_scal_factor)
        if sec_y_label is not None:
            ax2.set_ylabel(sec_y_label)
        ax.tick_params('x', length=0)
        ax2.tick_params('x', length=0)
        ax.grid(visible=False)
        ax2.grid(visible=False)
    else:
        ax.tick_params(axis='both', length=0)

    if extra_ops is not None:
        extra_ops(fig, ax)

    if on_end is not None:
        on_end(fig, ax)

    if not hide_legend:
        if legend_kwargs is None:
            ax.legend()
        else:
            ax.legend(**legend_kwargs)

    fig.set_size_inches(*set_figsize)
    fig.tight_layout(pad=0.1)

    plt.savefig(dest_dir / f'{fig_name}.pdf')
    plt.savefig(dest_dir / f'{fig_name}.png')


def filter_row(row: dict[str, str], filter: dict[str, str]) -> bool:
    for k, v in filter.items():
        if row[k] != v:
            return True
    return False


def plot_rate_vs_cores(data_dir: Path, dest_dir: Path) -> None:
    configs = {
        'norman': (SYSTEM_NAME, data_dir / 'norman_throughput.csv'),
        'e810': ('DPDK (E810)', data_dir / 'dpdk_throughput.csv')
    }

    data_filter = {
        'norman': {
            'pkt_size': '64',
            'queues_per_core': '4',
            'cpu_clock': '3100000'
        },
        'e810': {
            'pkt_size': '64',
            'queues_per_core': '1',
            'cpu_clock': '3100000'
        }
    }

    nb_cores_list = [1, 2, 4, 8]
    data = []
    for config_name, (label, config_file) in configs.items():
        rate_by_nb_cores = defaultdict(list)
        with open(config_file, newline='') as f:
            rd = csv.DictReader(f)
            for row in rd:
                if filter_row(row, data_filter[config_name]):
                    continue

                nb_cores = int(row['nb_cores'])
                pkt_size = int(row['pkt_size'])
                throughput = float(row['throughput'])
                packet_rate_mpps = (throughput / ((pkt_size + 20) * 8)) / 1e6
                rate_by_nb_cores[nb_cores].append(packet_rate_mpps)

        rate_medians = []
        rate_errors = []
        for nb_cores in nb_cores_list:
            rates = rate_by_nb_cores[nb_cores]
            rates.sort()
            rates = rates[1:-1]  # Remove min and max.
            median = statistics.median(rates)
            if len(rates) < 2:
                stddev = 0
                warn('Not enough samples to calculate stddev')
            else:
                stddev = statistics.stdev(rates)
            rate_medians.append(median)
            rate_errors.append(stddev)

        config_summary = {
            'medians': rate_medians,
            'errors': rate_errors,
            'label': label
        }
        data.append(config_summary)

    sec_y_scal_factor = ((64 + 20) * 8) / 1e3
    # sec_y_scal_factor = None

    def add_eth_line(fig, ax):
        ax.axhline(y=148.8, color='r', linestyle='--', lw=0.5,
                   label='100\\,Gb Ethernet')

    xtick_labels = nb_cores_list
    bar_plot('Number of cores', 'Packet rate (Mpps)', xtick_labels, data,
             'rate_vs_cores', dest_dir, set_figsize=figsize,
             legend_kwargs={'loc': 'lower right'},
             sec_y_scal_factor=sec_y_scal_factor,
             sec_y_label='Throughput (Gbps)', on_end=add_eth_line)


def plot_throughput_vs_cpu_clock(data_dir: Path, dest_dir: Path) -> None:
    configs = {
        # 'norman_64': (
        #     f'{SYSTEM_NAME} (64B)', data_dir / 'norman_throughput.csv'
        # ),
        'norman_64': (
            f'{SYSTEM_NAME}', data_dir / 'norman_throughput.csv'
        ),
        # 'norman_1024': (
        #     f'{SYSTEM_NAME} (64B)', data_dir / 'norman_throughput.csv'
        # ),
        # 'e810_64': ('DPDK (E810) (64B)', data_dir / 'dpdk_throughput.csv'),
        'e810_64': ('DPDK (E810)', data_dir / 'dpdk_throughput.csv'),
        # 'e810_1024': ('DPDK (E810) (64B)', data_dir / 'dpdk_throughput.csv')
    }

    data_filter = {
        'norman_64': {
            'pkt_size': '64',
            'queues_per_core': '4',
            'nb_cores': '1'
        },
        'e810_64': {
            'pkt_size': '64',
            'queues_per_core': '1',
            'nb_cores': '1'
        },
        # 'norman_1024': {
        #     'pkt_size': '1024',
        #     'queues_per_core': '4',
        #     'nb_cores': '1'
        # },
        # 'e810_1024': {
        #     'pkt_size': '1024',
        #     'queues_per_core': '1',
        #     'nb_cores': '1'
        # }
    }

    fig, ax = plt.subplots()
    fig.set_size_inches(*figsize)

    for config_name, (label, config_file) in configs.items():
        seen_clocks = set()
        throughput_by_clock = defaultdict(list)
        with open(config_file, newline='') as f:
            rd = csv.DictReader(f)
            for row in rd:
                if filter_row(row, data_filter[config_name]):
                    continue

                cpu_clock = int(row['cpu_clock']) / 1e6
                throughput_gbps = float(row['throughput']) / 1e9
                throughput_by_clock[cpu_clock].append(throughput_gbps)
                seen_clocks.add(cpu_clock)

        seen_clocks = list(sorted(seen_clocks, reverse=True))

        throughputs_medians = []
        throughputs_errors = []
        for clock in seen_clocks:
            throughputs = throughput_by_clock[clock]
            throughputs.sort()
            throughputs = throughputs[1:-1]
            median = statistics.median(throughputs)
            if len(throughputs) < 2:
                stddev = 0
                warn('Not enough samples to calculate stddev')
            else:
                stddev = statistics.stdev(throughputs)
            throughputs_medians.append(median)
            throughputs_errors.append(stddev)

        ax.errorbar(seen_clocks, throughputs_medians, label=label,
                    yerr=throughputs_errors, fmt='o-', markersize=2,
                    elinewidth=elinewidth, capsize=capsize, capthick=capthick)

    ax.set_xlabel('CPU clock (GHz)')
    ax.set_ylabel('Throughput (Gbps)')

    plt.legend(fontsize=doc.footnotesize)
    fig.tight_layout(pad=tight_layout_pad)

    fig_name = '_throughput_vs_cpu_clock'
    plt.savefig(dest_dir / f'{fig_name}.pdf')
    plt.savefig(dest_dir / f'{fig_name}.png')


def _generic_plot_rtt_vs_load(data_dir: Path, dest_dir: Path,
                              configs: dict[str, tuple[str, str]],
                              fig_name: str) -> None:
    fig, ax = plt.subplots()
    fig.set_size_inches(*figsize)

    # In Gbps.
    loads = [1, 10e9, 20e9, 30, 40, 50, 60, 70, 80, 90, 95, 100]

    # Convert to bps.
    loads = [load * 1_000_000_000 for load in loads]

    for config_name, (label, csv_file_pattern) in configs.items():
        p50s = []
        p99s = []
        p99_9s = []
        specific_loads = []
        for load in loads:
            csv_file = csv_file_pattern.replace('{load}', str(load))
            file_path = data_dir / csv_file
            if not file_path.exists():
                continue

            specific_loads.append(load / 1e9)
            data = np.loadtxt(data_dir / csv_file, delimiter=',')
            x = data[:, 0]  # Bins
            y = data[:, 1]  # Number of elements in each bin.

            # Sort by bins.
            order = x.argsort()
            x = x[order]
            y = y[order]

            # Normalize counters.
            y /= y.sum()

            cumsum_y = np.cumsum(y)

            # Convert from ns to us.
            x /= 1e3

            p50 = x[np.searchsorted(cumsum_y, 0.5)]
            p99 = x[np.searchsorted(cumsum_y, 0.99)]
            p99_9 = x[np.searchsorted(cumsum_y, 0.999)]

            p50s.append(p50)
            p99s.append(p99)
            p99_9s.append(p99_9)

        ax.plot(specific_loads, p50s, linewidth=linewidth,
                label=f'{label} 50\\%')
        ax.plot(specific_loads, p99s, linewidth=linewidth,
                label=f'{label} 99\\%')
        ax.plot(specific_loads, p99_9s, linewidth=linewidth,
                label=f'{label} 99.9\\%')

    ax.set_ylim(0, 50)

    ax.set_xlabel('Offered load (Gbps)')
    ax.set_ylabel(r"Latency ({\textmu}s)")
    fig.tight_layout(pad=tight_layout_pad)

    plt.legend(fontsize=doc.footnotesize)

    plt.savefig(dest_dir / f'{fig_name}.pdf')
    plt.savefig(dest_dir / f'{fig_name}.png')


def plot_rtt_vs_load(data_dir: Path, dest_dir: Path):
    fig_name = 'rtt_vs_load'
    configs = {
        'norman': (SYSTEM_NAME, 'norman_hist-64_1_4_3100000_{load}gbps.csv'),
        'e810': ('DPDK (E810)', 'e810_hist-64_1_4_3100000_{load}gbps.csv'),
    }
    _generic_plot_rtt_vs_load(data_dir, dest_dir, configs, fig_name)


def plot_pcie_bw(data_dir: Path, dest_dir: Path) -> None:
    pass


def plot_rtt_vs_load_reactive_desc(data_dir: Path, dest_dir: Path) -> None:
    fig_name = 'rtt_vs_load_reactive_desc'
    configs = {
        'reactive_desc': (
            'Reactive',
            'norman_hist-64_1_4_3100000_{load}.csv'
        ),
        'desc_per_pkt': (
            'Per packet',
            'norman_desc_per_pkt_hist-64_1_4_3100000_{load}.csv'
        ),
    }
    _generic_plot_rtt_vs_load(data_dir, dest_dir, configs, fig_name)


def plot_rate_vs_nb_pkt_queues(data_dir: Path, dest_dir: Path) -> None:
    configs = {
        'single_dsc_queue': (
            'Dsc. queue per thread', data_dir / 'norman_throughput.csv'
        ),
        'multiple_dsc_queue': (
            'Dsc. queue per pkt. queue',
            data_dir / 'norman_mult_dsc_queue_throughput.csv'
        )
    }

    data_filter = {
        'single_dsc_queue': {
            'pkt_size': '64',
            'cpu_clock': '3100000',
            'nb_cores': 1,
        },
        'multiple_dsc_queue': {
            'pkt_size': '64',
            'cpu_clock': '3100000',
            'nb_cores': 1,
        }
    }

    nb_queues_list = [1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024]
    data = []
    for config_name, (label, config_file) in configs.items():
        rate_by_nb_queues = defaultdict(list)
        with open(config_file, newline='') as f:
            rd = csv.DictReader(f)
            for row in rd:
                if filter_row(row, data_filter[config_name]):
                    continue

                nb_queues = int(row['queues_per_core'])
                pkt_size = int(row['pkt_size'])
                throughput = float(row['throughput'])
                packet_rate_mpps = (throughput / ((pkt_size + 20) * 8)) / 1e6
                rate_by_nb_queues[nb_queues].append(packet_rate_mpps)

        rate_medians = []
        rate_errors = []
        for nb_queues in nb_queues_list:
            rates = rate_by_nb_queues[nb_queues]
            median = statistics.median(rates)
            if len(rates) < 2:
                stddev = 0
                warn('Not enough samples to calculate stddev')
            else:
                stddev = statistics.stdev(rates)
            rate_medians.append(median)
            rate_errors.append(stddev)

        config_summary = {
            'medians': rate_medians,
            'errors': rate_errors,
            'label': label
        }
        data.append(config_summary)

    xtick_labels = nb_queues_list
    bar_plot('Number of packet queues', 'Packet rate (Mpps)', xtick_labels,
             data, 'rate_vs_nb_pkt_queues', dest_dir, set_figsize=figsize,
             legend_kwargs={'loc': 'lower right'})


def plot_latency_cdf(data_dir: Path, dest_dir: Path) -> None:
    # Data parameters.
    configs = [
        ('0.1Gbps', 'norman_hist_64_bytes_1_core_rate_1_1000.csv'),
        ('1Gbps', 'norman_hist_64_bytes_1_core_rate_1_100.csv'),
        ('10Gbps', 'norman_hist_64_bytes_1_core_rate_1_10.csv'),
        ('95Gbps', 'norman_hist_64_bytes_1_core_rate_41_58.csv'),
        ('99Gbps', 'norman_hist_64_bytes_1_core_rate_14_19.csv'),
    ]

    fig, ax = plt.subplots()
    fig.set_size_inches(*figsize_third)

    max_p99_9 = 0
    min_p0 = np.inf

    for config_name, csv_file in configs:
        data = np.loadtxt(data_dir / csv_file, delimiter=',')
        x = data[:, 0]  # Bins
        y = data[:, 1]  # Number of elements in each bin.

        # Sort by bins.
        order = x.argsort()
        x = x[order]
        y = y[order]

        # Normalize counters.
        y /= y.sum()

        cumsum_y = np.cumsum(y)

        # Convert from ns to us.
        x /= 1e3

        p50 = x[np.searchsorted(cumsum_y, 0.5)]
        p99 = x[np.searchsorted(cumsum_y, 0.99)]
        p99_9 = x[np.searchsorted(cumsum_y, 0.999)]
        p99_99 = x[np.searchsorted(cumsum_y, 0.9999)]

        print(config_name, 'RTT percentiles:')
        print(f'50%: {p50} us')
        print(f'99%: {p99} us')
        print(f'99.9%: {p99_9} us')
        print(f'99.99%: {p99_99} us')

        ax.plot(x, cumsum_y, linewidth=linewidth, label=config_name)
        max_p99_9 = max(max_p99_9, p99_9)
        min_p0 = min(min_p0, x[0])

    ax.set_xlabel(r"Latency ({\textmu}s)")
    ax.set_ylabel("CDF")
    ax.set_xlim(math.floor(min_p0), math.ceil(max_p99_9))
    fig.tight_layout(pad=tight_layout_pad)

    # plt.legend(loc='upper left', fontsize=doc.footnotesize)
    plt.legend(loc='lower right', fontsize=doc.footnotesize)

    fig_name = 'latency_cdf'
    plt.savefig(dest_dir / f'{fig_name}.pdf')
    plt.savefig(dest_dir / f'{fig_name}.png')


def main():
    if (len(sys.argv) != 3):
        sys.stderr.write(f'usage: {sys.argv[0]} DATA_DIR PLOT_DIR\n')
        sys.exit(1)

    data_dir = Path(sys.argv[1])
    plot_dir = Path(sys.argv[2])

    plots: list[Callable[[Path, Path], None]] = [
        plot_rate_vs_cores,
        plot_throughput_vs_cpu_clock,
        plot_rtt_vs_load,
        plot_pcie_bw,
        plot_rtt_vs_load_reactive_desc,
        plot_rate_vs_nb_pkt_queues,
        plot_latency_cdf,
    ]

    for plot in plots:
        plot(data_dir, plot_dir)


if __name__ == '__main__':
    main()
