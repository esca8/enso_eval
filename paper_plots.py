#!/usr/bin/env python3

import math
import sys

from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt

import numpy as np

from pubplot import Document
from pubplot.document_classes import usenix

inches_per_pt = 1.0 / 72.27
golden_ratio = (1.0 + math.sqrt(5.0)) / 2.0
doc = Document(usenix)
width = doc.columnwidth
height = width / golden_ratio
width = width * inches_per_pt
height = height * inches_per_pt
figsize = [width, height]

width_third = doc.textwidth / 3
height_third = width_third / golden_ratio
width_third = width_third * inches_per_pt
height_third = height_third * inches_per_pt
figsize_third = [width_third, height_third]

tight_layout_pad = 0.01
linewidth = 2


palette = ["dodgerblue", "#2ca02c", "#ed7d31", "#a5a5a5"]

prop_cycle = mpl.cycler('color', palette)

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


def plot_latency_cdf(data_dir, dest_dir):
    # Data parameters.
    configs = [
        ('Test', 'hist.csv')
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

    ax.set_ylabel("CDF")
    ax.set_xlabel(r"Latency ({\textmu}s)")
    ax.set_xlim(math.floor(min_p0), math.ceil(max_p99_9))
    fig.tight_layout(pad=tight_layout_pad)

    plt.legend(loc='upper left', fontsize=doc.footnotesize)

    fig_name = 'latency_cdf'
    plt.savefig(dest_dir / f'{fig_name}.pdf')
    plt.savefig(dest_dir / f'{fig_name}.png')


def main():
    if (len(sys.argv) != 3):
        sys.stderr.write(f'usage: {sys.argv[0]} DATA_DIR DESTINATION_DIR\n')
        sys.exit(1)

    data_dir = Path(sys.argv[1])
    destination_dir = Path(sys.argv[2])

    plots = [
        plot_latency_cdf,
    ]

    for plot in plots:
        plot(data_dir, destination_dir)


if __name__ == '__main__':
    main()
