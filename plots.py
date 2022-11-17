#!/usr/bin/env python3

import csv
import os
import re
import sys
from math import sqrt

from collections import defaultdict
from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pubplot as pb

from pubplot import Document
from pubplot.document_classes import usenix


inches_per_pt = 1.0 / 72.27
golden_ratio = (1.0 + sqrt(5.0)) / 2.0


# this is Tol from here: https://davidmathlogic.com/colorblind/
palette = [
    (51 / 255, 34 / 255, 136 / 255),
    (17 / 255, 119 / 255, 51 / 255),
    (136 / 255, 204 / 255, 238 / 255),
    (136 / 255, 34 / 255, 85 / 255),
    (221 / 255, 204 / 255, 119 / 255),
    (68 / 255, 170 / 255, 153 / 255),
]

prop_cycle = mpl.cycler("color", palette)

doc = Document(usenix)
# width = doc.textwidth / 3
width = doc.columnwidth
height = width / golden_ratio
width = width * inches_per_pt
height = height * inches_per_pt
figsize = [width, height]

# prop_cycle += cycler('marker', ['.', '^', 'x', 'v', 'D', '*', '>', '+'])

style = {
    # line styles
    # 'axes.prop_cycle': prop_cycle,
    # grid
    "grid.color": "0.3",
    "grid.linestyle": ":",
    "grid.linewidth": 0.5,
    "axes.grid": True,
    "axes.axisbelow": True,
    "axes.grid.axis": "y",
    # patch edges
    "patch.edgecolor": "black",
    "patch.force_edgecolor": True,
    "patch.linewidth": 0.5,
    # remove top and right margin
    "axes.spines.right": False,
    "axes.spines.top": False,
    # font
    "font.family": "sans-serif",
    "font.size": doc.scriptsize,
    "axes.labelsize": doc.scriptsize,
    "legend.fontsize": doc.scriptsize,  # 6,
    "xtick.labelsize": doc.scriptsize,
    "ytick.labelsize": doc.scriptsize,
    # legend
    "legend.handlelength": 1,
    "legend.handleheight": 1,
}

for k, v in style.items():
    mpl.rcParams[k] = v


def read_goodput_file(file_name):
    goodputs = []
    with open(file_name) as f:
        for l in f.readlines():
            l_split = l.split(" ")
            if len(l_split) != 3:
                continue
            goodputs.append(float(l_split[1]))
    goodputs = np.array(goodputs) / 1e3
    return np.median(goodputs), goodputs.std()


def read_goodput_data(data_dir):
    data = {}
    for file_name in data_dir.glob("*.txt"):
        median, error = read_goodput_file(file_name)
        data[file_name.name] = (median, error)
    return data


def read_moongen_file(file_name, field):
    df = pd.read_csv(file_name)
    # packet_rate = df
    packet_rate = df[df.Direction == "RX"][field]
    packet_rate = packet_rate[1:-1]  # Ignores first and last
    return packet_rate.median(), packet_rate.std()


def read_data(data_dir, field, scale=1.0):
    data = {}

    category = [c for c in data_dir.iterdir() if c.is_dir()]

    for c in category:
        category_data = {}
        for file_name in c.glob("mg_*.csv"):
            # value = int(re.findall(r'\d+', file_name.name)[0])
            median, error = read_moongen_file(file_name, field)
            category_data[file_name.name] = (median * scale, error * scale)

        data[c.name] = category_data

    return data


def bar_plot(
    xlabel,
    ylabel,
    xtick_labels,
    data,
    fig_name,
    dest_dir,
    set_figsize=None,
    legend_kwargs=None,
    hide_legend=False,
    extra_ops=None,
):
    x = np.arange(len(xtick_labels))  # the xtick_labels locations
    nb_catgs = len(data)
    bar_width = 0.7 / nb_catgs  # the width of the bars
    offset = bar_width * (1 - nb_catgs) / 2

    fig, ax = plt.subplots()

    for d in data:
        ax.bar(
            x + offset,
            d["medians"],
            bar_width,
            yerr=d["errors"],
            label=d["label"],
        )
        offset += bar_width

    if xlabel is not None:
        ax.set_xlabel(xlabel)
    if ylabel is not None:
        ax.set_ylabel(ylabel)
    ax.set_xticks(x)
    ax.set_xticklabels(xtick_labels)
    # ax.legend()
    if not hide_legend:
        if legend_kwargs is None:
            plt.legend()
            # plt.legend(bbox_to_anchor=(0., 1.02, 1., .102), loc='lower left',
            #         ncol=2, mode="expand", borderaxespad=0., fontsize=6)
        else:
            plt.legend(**legend_kwargs)

    if set_figsize is None:
        set_figsize = figsize

    fig.set_size_inches(*set_figsize)
    fig.tight_layout(pad=0.5)
    plt.tick_params(axis="both", length=0)

    if extra_ops is not None:
        extra_ops(fig, ax)

    plt.savefig(dest_dir / f"{fig_name}.pdf")
    plt.close()


ranges = {
    "dsc_buf_s": [256],
    # 'pkt_buf_s': [1024],
    "pkt_buf_s": [1024, 4096],
    "batch_s": [32, 64, 128],
    "pkt_s": [64, 128, 256, 512, 1024],
    "cores": [1, 2, 4, 8, 16],
    "queues": [1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024],
}


labels = {
    "dsc_buf_s": "Descriptor Buffer size (#descriptors)",
    "pkt_buf_s": "Packet Buffer size (#flits)",
    "batch_s": "Batch size (#pkts)",
    "pkt_s": "Packet size (bytes)",
    "cores": "Number of cores",
    "queues": "Number of queues",
    "rate": "Throughput (Gbps)",
}


def generic_bar_plot(
    data_file, dest_dir, x, y, z, fig_name=None, pktgen=None, **kwargs
):
    fixed_args = kwargs
    data = []
    data_by_z = defaultdict(lambda: defaultdict(list))

    def get_pkt_s(row):
        if "pkt_s" in fixed_args:
            return fixed_args["pkt_s"]
        if x == "pkt_s":
            return row[x]
        if y == "pkt_s":
            return row[y]
        return None

    pktgen_rate_by_pkt_size = {}

    if pktgen is not None:
        with open(pktgen, newline="") as f:
            rd = csv.DictReader(f)
            pktgen_rate_by_pkt_size = {}
            for row in rd:
                pktgen_rate_by_pkt_size[int(row["pkt_s"])] = int(row["rate"])

    with open(data_file, newline="") as f:
        rd = csv.DictReader(f)
        for row in rd:
            row = {k: int(v) for k, v in row.items()}
            if fixed_args.items() <= row.items():
                # all the fixed args matched, adding to the index
                value = row[y]
                pkt_s = get_pkt_s(row)
                if (
                    pktgen_rate_by_pkt_size
                    and value > pktgen_rate_by_pkt_size[pkt_s]
                ):
                    value = pktgen_rate_by_pkt_size[pkt_s]
                data_by_z[row[z]][row[x]].append(value)

    for z_value in ranges[z]:
        medians = []
        errors = []
        for x_value in ranges[x]:
            values = data_by_z[z_value][x_value]
            values = np.array(values)
            medians.append(np.median(values))
            errors.append(values.std())

        entry = {
            "label": z_value,
            "medians": medians,
            "errors": errors,
        }
        data.append(entry)

    legend_kwargs = {
        "bbox_to_anchor": (0.0, 1.02, 1.0, 0.102),
        "loc": "lower left",
        "ncol": 4,
        "mode": "expand",
        "borderaxespad": 0.0,
        "title": labels[z],
    }

    if fig_name is None:
        fig_name = f"{x}-{y}-{z}-"
        fig_name += "-".join(f"{k}_{v}" for k, v in fixed_args.items())
    my_figsize = [width, height]
    hide_legend = False

    def extra_ops(fig, ax):
        if pktgen is None:
            return

        if x == "pkt_s":
            pktgen_rate = []
            for pkt_s in ranges["pkt_s"]:
                pktgen_rate.append(pktgen_rate_by_pkt_size[pkt_s])
        else:
            pktgen_rate = [pktgen_rate_by_pkt_size[fixed_args["pkt_s"]]] * len(
                ranges[x]
            )

        ax.plot(pktgen_rate, label="Packet generator")

    bar_plot(
        labels[x],
        labels[y],
        ranges[x],
        data,
        fig_name,
        dest_dir,
        set_figsize=my_figsize,
        legend_kwargs=legend_kwargs,
        hide_legend=hide_legend,
        extra_ops=extra_ops,
    )


def main():
    if len(sys.argv) != 3:
        sys.stderr.write(
            f"usage: {sys.argv[0]} <data dir> <destination_dir>\n"
        )
        sys.exit(1)

    data_dir = Path(sys.argv[1])
    dest_dir = Path(sys.argv[2])

    os.makedirs(dest_dir, exist_ok=True)

    # data_bps = read_goodput_data(data_dir)

    # plot_pkt_size_increase(data_bps, destination_dir, False)
    # plot_nb_rules_increase(destination_dir, False)

    data_file = data_dir / "results.csv"
    # pktgen_file = data_dir / 'pktgen.csv'
    pktgen_file = None

    # for pkt_s in ranges['pkt_s']:
    #     generic_bar_plot(data_file, dest_dir, 'queues', 'rate', 'batch_s',
    #                      h_upd=0, pkt_s=pkt_s, cores=1, buf_s=8191, pktgen=None)

    for pkt_buf_s in ranges["pkt_buf_s"]:
        generic_bar_plot(
            data_file,
            dest_dir,
            "pkt_s",
            "rate",
            "queues",
            pkt_buf_s=pkt_buf_s,
            cores=1,
            batch_s=64,
            dsc_buf_s=256,
            pktgen=pktgen_file,
        )


if __name__ == "__main__":
    main()
