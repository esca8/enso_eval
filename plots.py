#!/usr/bin/env python3.6

import os
import re
import sys
from math import sqrt

from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pubplot as pb

from pubplot import Document
from pubplot.document_classes import usenix


real_trace_name = 'mg_2013-12-17_capture1.csv'

inches_per_pt = 1.0 / 72.27
golden_ratio = (1.0 + sqrt(5.0)) / 2.0

# cmap = mpl.cm.get_cmap('Set2')
# bins = np.linspace(0, 1, 8)
# palette = list(map(tuple, cmap(bins)[:, :3]))
# print(palette)
# palette = [(0.8, 0.4, 0), (0.35, 0.7, 0.9), (0, 0.6, 0.5), (0.95, 0.9, 0.25), (0, 0.45, 0.7), (0.9, 0.6, 0)]
# palette = [(86/255, 180/255, 233/255), (0, 158/255, 115/255), (240/255, 228/255, 66/255), (0/255, 114/255, 178/255)]

# this is Tol from here: https://davidmathlogic.com/colorblind/
palette = [(51/255, 34/255, 136/255), (17/255, 119/255, 51/255), (136/255, 204/255, 238/255), (136/255, 34/255, 85/255), (221/255, 204/255, 119/255), (68/255, 170/255, 153/255)]

prop_cycle = mpl.cycler('color', palette)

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
    'axes.prop_cycle': prop_cycle,

    # grid
    'grid.color': '0.3',
    'grid.linestyle': ':',
    'grid.linewidth': 0.5,
    'axes.grid': True,
    'axes.axisbelow': True,
    'axes.grid.axis': 'y',

    # patch edges
    'patch.edgecolor': 'black',
    'patch.force_edgecolor': True,
    'patch.linewidth': 0.5,

    # remove top and right margin
    'axes.spines.right': False,
    'axes.spines.top': False,

    # font
    'font.family': 'sans-serif',
    'font.size': doc.scriptsize,
    'axes.labelsize': doc.scriptsize,
    'legend.fontsize': doc.scriptsize, #6,
    'xtick.labelsize': doc.scriptsize,
    'ytick.labelsize': doc.scriptsize,

    # legend
    'legend.handlelength': 1,
    'legend.handleheight': 1,
}

for k, v in style.items():
    mpl.rcParams[k] = v


def read_goodput_file(file_name):
    goodputs = []
    with open(file_name) as f:
        for l in f.readlines():
            l_split = l.split(' ')
            if len(l_split) != 3:
                continue
            goodputs.append(float(l_split[1]))
    goodputs = np.array(goodputs) / 1e3
    return np.median(goodputs), goodputs.std()


def read_goodput_data(data_dir):
    data = {}
    for file_name in data_dir.glob(f'*.txt'):
        median, error = read_goodput_file(file_name)
        data[file_name.name] = (median, error)
    return data


def read_moongen_file(file_name, field):
    df = pd.read_csv(file_name)
    # packet_rate = df
    packet_rate = df[df.Direction == 'RX'][field]
    packet_rate = packet_rate[1:-1]  # Ignores first and last
    return packet_rate.median(), packet_rate.std()


def read_data(data_dir, field, scale=1.0):
    data = {}

    category = [c for c in data_dir.iterdir() if c.is_dir()]

    for c in category:
        category_data = {}
        for file_name in c.glob(f'mg_*.csv'):
            # value = int(re.findall(r'\d+', file_name.name)[0])
            median, error = read_moongen_file(file_name, field)
            category_data[file_name.name] = (median*scale, error*scale)

        data[c.name] = category_data

    return data


def bar_plot(xlabel, ylabel, xtick_labels, data, fig_name, dest_dir, 
             set_figsize=None, legend_kwargs=None, hide_legend=False):
    x = np.arange(len(xtick_labels))  # the xtick_labels locations
    nb_catgs = len(data)
    bar_width = 0.7/nb_catgs  # the width of the bars
    offset = bar_width * (1 - nb_catgs) / 2

    fig, ax = plt.subplots()

    for d in data:
        ax.bar(x + offset, d['medians'], bar_width, yerr=d['errors'],
               label=d['label'])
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
    plt.tick_params(axis='both', length = 0)
    plt.savefig(dest_dir / f'{fig_name}.pdf')
    plt.close()


# this is a barplot with pkt size on the x axis and throughput in the y axis
def plot_pkt_size_increase(raw_data, dest_dir, pps):
    xlabel = 'Packet size (bytes)'
    if pps:
        ylabel = 'Processing rate (Mpps)'
    else:
        ylabel = 'Goodput (Gbps)'
    # xtick_labels = ['64', '128', '256', '512', '1024', '1518']
    xtick_labels = ['128', '256', '512', '1024', '1518']
    labels = {
        'fd': 'Front Door',
        'fd_copy': 'Front Door (POSIX)',
        'linux': 'Linux',
    }
    data = []
    for solution in ['linux',]: # 'fd', 'fd_copy', 
        entry = {
            'label': labels[solution],
            'medians': [],
            'errors': [],
        }
        for pkt_size in xtick_labels:
            # print(raw_data[f'{solution}_{nf}'])
            median, error = raw_data[f'{solution}_udp_{pkt_size}.txt']
            entry['medians'].append(median)
            entry['errors'].append(error)

        data.append(entry)

    # HACK should read this data from a file...
    entry = {
        'label': labels['fd'],
        'medians': [6.05, 15.0, 28.5, 32.6, 73.9],
        'errors': [0, 0, 0, 0, 0],
    }
    data.append(entry)

    fig_name = f'pkt_size_increase'
    if pps:
        fig_name += '_pps'
    else:
        fig_name += '_bps'

    my_figsize = [width, height]
    legend_kwargs = {
        # 'bbox_to_anchor': (0., 1.02, 1., .102),
        # 'loc': 'lower left',
        # 'ncol': 1,
        # 'mode': "expand",
        # 'borderaxespad': 0.,
    }

    hide_legend = False

    bar_plot(
        xlabel, ylabel, xtick_labels, data, fig_name, dest_dir,
        set_figsize=my_figsize, legend_kwargs=legend_kwargs,
        hide_legend=hide_legend
    )



# this is a barplot with pkt size on the x axis and throughput in the y axis
def plot_nb_rules_increase(dest_dir, pps):
    xlabel = 'Number of flow rules'
    if pps:
        ylabel = 'Number of flow rules'
    else:
        ylabel = 'Goodput (Gbps)'
    # xtick_labels = ['64', '128', '256', '512', '1024', '1518']
    xtick_labels = ['0', '500', '1000', '1500', '2000']
    labels = {
        'fd': 'Front Door',
        'fd_copy': 'Front Door (POSIX)',
        'linux': 'Linux',
    }
    data = []
    # for solution in ['linux',]: # 'fd', 'fd_copy', 
    #     entry = {
    #         'label': labels[solution],
    #         'medians': [],
    #         'errors': [],
    #     }
    #     for pkt_size in xtick_labels:
    #         # print(raw_data[f'{solution}_{nf}'])
    #         median, error = raw_data[f'{solution}_udp_{pkt_size}.txt']
    #         entry['medians'].append(median)
    #         entry['errors'].append(error)

    #     data.append(entry)

    # HACK should read this data from a file...
    entry = {
        'label': 'lal',
        'medians': [73.9, 71.0, 72.9, 69.0, 72.9],
        'errors': [0, 0, 0, 0, 0],
    }
    data.append(entry)

    fig_name = f'nb_rules_increase'
    if pps:
        fig_name += '_pps'
    else:
        fig_name += '_bps'

    my_figsize = [width, height]
    legend_kwargs = {
        # 'bbox_to_anchor': (0., 1.02, 1., .102),
        # 'loc': 'lower left',
        # 'ncol': 1,
        # 'mode': "expand",
        # 'borderaxespad': 0.,
    }

    hide_legend = True

    bar_plot(
        xlabel, ylabel, xtick_labels, data, fig_name, dest_dir,
        set_figsize=my_figsize, legend_kwargs=legend_kwargs,
        hide_legend=hide_legend
    )

def main():
    if (len(sys.argv) != 3):
        sys.stderr.write(f'usage: {sys.argv[0]} <data dir> <destination_dir>\n')
        sys.exit(1)

    data_dir = Path(sys.argv[1])
    destination_dir = Path(sys.argv[2])

    os.makedirs(destination_dir, exist_ok=True)

    data_bps = read_goodput_data(data_dir)

    plot_pkt_size_increase(data_bps, destination_dir, False)
    plot_nb_rules_increase(destination_dir, False)

if __name__ == "__main__":
    main()
