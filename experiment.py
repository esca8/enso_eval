#!/usr/bin/env python3

import ipaddress
import itertools
import math
import os
import re
import select
import signal
import socket
import subprocess
import sys
import termios
import time
import tty

from collections import defaultdict

import click
import paramiko

from fpga_pkt_gen.frontend.fpga_pktgen import FpgaPktgen
from fpga_pkt_gen.frontend.generate_synthetic_trace import generate_pcap

EVAL_PATH = '/home/sadok/norman_eval'
FPGA_PKTGEN_PATH = f'{EVAL_PATH}/fpga_pkt_gen'
MAX_NB_PCAP_FLITS = 16384  # applies to FPGA pktgen only
RESULTS_PATH = '.'
DEFAULT_FPGA = '1-13'
DEFAULT_PKTGEN_FPGA = '1-12'
DEFAULT_DSC_BUF_SIZE = 1024
DEFAULT_PKT_BUF_SIZE = 4192
DEFAULT_NB_TX_CREDITS = 500
DEFAULT_ETH_PORT = 1  # Can be 0 or 1.
DEFAULT_NB_FALLBACK_QUEUES = 0
DEFAULT_BATCH_SIZE = 64
DEFAULT_OUTLET = '192.168.1.5'
DEFAULT_PKT_SIZE = 64
DEFAULT_NB_PKTS = 8388608  # power of 2
PORT = 80

LOAD_BITSTREAM_CMD = f'{EVAL_PATH}/helper_scripts/load_bitstream.sh'
RUN_CONSOLE_CMD = f'{EVAL_PATH}/helper_scripts/run_console.sh'
RUN_APP_CMD = f'{EVAL_PATH}/helper_scripts/run_app.sh'
RUN_DISPATCHER_CMD = f'{EVAL_PATH}/helper_scripts/run_dispatcher.sh'
RUN_PKTGEN_CMD = f'{EVAL_PATH}/helper_scripts/run_pktgen.sh'
SETUP_SW_CMD = f'{EVAL_PATH}/helper_scripts/setup_sw.sh'


# from here: https://stackoverflow.com/a/287944/2027390
class bcolors:
    HEADER = '\033[95m'
    OKBLUE = '\033[94m'
    OKGREEN = '\033[92m'
    WARNING = '\033[93m'
    FAIL = '\033[91m'
    ENDC = '\033[0m'
    BOLD = '\033[1m'
    UNDERLINE = '\033[4m'


def get_ssh_client(host, nb_retries=0, retry_interval=1):
    # adapted from https://gist.github.com/acdha/6064215
    client = paramiko.SSHClient()
    client._policy = paramiko.WarningPolicy()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    ssh_config = paramiko.SSHConfig()
    user_config_file = os.path.expanduser("~/.ssh/config")
    if os.path.exists(user_config_file):
        with open(user_config_file) as f:
            ssh_config.parse(f)

    cfg = {'hostname': host}

    user_config = ssh_config.lookup(host)

    for k in ('hostname', 'username', 'port'):
        if k in user_config:
            cfg[k] = user_config[k]

    if 'user' in user_config:
        cfg['username'] = user_config['user']

    if 'proxycommand' in user_config:
        cfg['sock'] = paramiko.ProxyCommand(user_config['proxycommand'])

    if 'identityfile' in user_config:
        cfg['pkey'] = paramiko.RSAKey.from_private_key_file(
                        user_config['identityfile'][0])

    trial = 0
    while True:
        if trial > nb_retries:
            raise paramiko.ssh_exception.NoValidConnectionsError
        trial += 1
        try:
            client.connect(**cfg)
            break
        except KeyboardInterrupt as e:
            raise e
        except:
            time.sleep(retry_interval)
            continue

    return client


def remote_command(client, command, pty=False, print_command=False):
    transport = client.get_transport()
    session = transport.open_session()

    if pty:
        session.setblocking(0)
        session.get_pty()

    session.exec_command(command)

    if print_command:
        print(f'exp command: {command}')

    return session


def download_file(host, remote_path, local_path):
    subprocess.run(['scp', '-r', f'{host}:{remote_path}', local_path])


def remove_remote_file(host, remote_path):
    subprocess.run(['ssh', host, 'rm', remote_path])


def watch_command(command, stop_condition=None, keyboard_int=None,
                  timeout=None, stdout=True, stderr=True, stop_pattern=None,
                  max_match_length=1024):
    if stop_condition is None:
        stop_condition = command.exit_status_ready

    if timeout is not None:
        deadline = time.time() + timeout

    output = ''

    def continue_running():
        if (stop_pattern is not None):
            search_len = min(len(output), max_match_length)
            if re.search(stop_pattern, output[-search_len:]):
                return False
        return not stop_condition()

    try:
        while continue_running():
            time.sleep(0.01)

            if command.recv_ready():
                data = command.recv(512)
                decoded_data = data.decode('utf-8')
                output += decoded_data
                if stdout:
                    sys.stdout.write(decoded_data)
                    sys.stdout.flush()

            if command.recv_stderr_ready():
                data = command.recv_stderr(512)
                decoded_data = data.decode('utf-8')
                output += decoded_data
                if stderr:
                    sys.stderr.write(decoded_data)
                    sys.stderr.flush()

            if (timeout is not None) and (time.time() > deadline):
                break
    except KeyboardInterrupt:
        if keyboard_int is None:
            raise
        keyboard_int()
        raise

    return output


def run_console_commands(console, commands, timeout=1, console_pattern=None):
    if not isinstance(commands, list):
        commands = [commands]

    if console_pattern is not None:
        console_pattern_len = len(console_pattern)
    else:
        console_pattern_len = None

    for cmd in commands:
        console.send(cmd + '\n')
        watch_command(console, keyboard_int=lambda: console.send('\x03'),
                      timeout=timeout, stop_pattern=console_pattern,
                      max_match_length=console_pattern_len)


def launch_console(ssh_client, max_retries=5, ensure_clean=False, fpga=None):
    retries = 0

    if fpga is None:
        fpga = DEFAULT_FPGA

    while True:
        app = remote_command(ssh_client, RUN_CONSOLE_CMD, pty=True)
        watch_command(app, keyboard_int=lambda: app.send('\x03'), timeout=10)

        app.send('source path.tcl\n')
        output = watch_command(app, keyboard_int=lambda: app.send('\x03'),
                               timeout=2)
        lines = output.split('\n')
        lines = [ln for ln in lines if f'@1#{fpga}#Intel ' in ln and ': ' in ln]

        if len(lines) == 1:
            break

        app.send('\x03')

        retries += 1
        if retries >= max_retries:
            print(f'Failed to determine device {retries} times')
            sys.exit(3)

        print('Can\'t determine device, retrying')
        time.sleep(1)

    device = lines[0].split(':')[0]

    run_console_commands(app, f'set_jtag {device}\n', console_pattern='\r\n% ')

    # make sure registers are zeroed
    if ensure_clean:
        app.send('read_pcie\n')
        output = watch_command(app, keyboard_int=lambda: app.send('\x03'),
                               timeout=0.5)
        lines = [ln for ln in output.split('\n') if ' : 0x' in ln]
        for ln in lines:
            reg_value = ln.split(' : ')[1]
            if int(reg_value, 16) != 0:
                print(reg_value)
                return None

    return app


def power_cycle_server(main_server, main_server_outlet_ip, aux_machine):
    main_server_ssh = get_ssh_client(main_server)
    aux_machine_ssh = get_ssh_client(aux_machine)

    app = remote_command(main_server_ssh, 'sudo poweroff')
    watch_command(app, keyboard_int=lambda: app.send('\x03'))
    main_server_ssh.close()

    print('Waiting for server to power off')
    time.sleep(30)

    app = remote_command(
        aux_machine_ssh,
        f'tplink-smarthome-api setPowerState {main_server_outlet_ip} false'
    )
    watch_command(app, keyboard_int=lambda: app.send('\x03'))
    time.sleep(5)
    app = remote_command(
        aux_machine_ssh,
        f'tplink-smarthome-api setPowerState {main_server_outlet_ip} true'
    )
    watch_command(app, keyboard_int=lambda: app.send('\x03'))
    aux_machine_ssh.close()


def setup(server, server_outlet_ip, dsc_buf_size, pkt_buf_size, tx_credits,
          ethernet_port, fallback_queues, desc_per_pkt, enable_rr, batch_size,
          aux_machine, power_cycle=False, reboot=False, fpga=None,
          interactive=False, leave_console_open=False):
    if fpga is None:
        fpga = DEFAULT_FPGA

    signal.signal(signal.SIGINT, signal.default_int_handler)

    ssh_client = get_ssh_client(server)

    retries = 0
    while True:
        while True:
            app = remote_command(ssh_client, f'{LOAD_BITSTREAM_CMD} {fpga}',
                                 pty=True)
            output = watch_command(app, keyboard_int=lambda: app.send('\x03'))
            status = app.recv_exit_status()
            if status == 0:
                break

            if 'Synchronization failed' in output:
                if power_cycle:
                    print('Synchronization failed, power cycling...')
                    power_cycle_server(server, server_outlet_ip, aux_machine)
                    ssh_client = get_ssh_client(server, nb_retries=100)
                else:
                    print('Synchronization failed, use --powercycle to power '
                          'cycle')

            retries += 1
            if retries >= 5:
                print(f'Failed to load bitstream {retries} times')
                sys.exit(2)

            print('Failed to load bitstream, retrying')

        if reboot:
            app = remote_command(ssh_client, 'sudo reboot')
            watch_command(app, keyboard_int=lambda: app.send('\x03'))
            ssh_client.close()

            time.sleep(2)

            ssh_client = get_ssh_client(server, nb_retries=100)

        jtag_console = launch_console(ssh_client, ensure_clean=True, fpga=fpga)
        if jtag_console is not None:
            break

        print('Registers are not zeroed, reloading bitstream')

    commands = [
        f'set_dsc_buf_size {dsc_buf_size}',
        f'set_pkt_buf_size {pkt_buf_size}',
        f'set_nb_tx_credits {tx_credits}',
        f'set_eth_port {ethernet_port}',
        f'set_nb_fallback_queues {fallback_queues}',
    ]

    if desc_per_pkt:
        commands.append('enable_desc_per_pkt')

    if enable_rr:
        commands.append('enable_rr')

    run_console_commands(jtag_console, commands, console_pattern='\r\n% ')

    sw_setup = remote_command(
        ssh_client,
        f'{SETUP_SW_CMD} {dsc_buf_size} {pkt_buf_size} {batch_size}', pty=True
    )
    watch_command(sw_setup, keyboard_int=lambda: sw_setup.send('\x03'))
    status = sw_setup.recv_exit_status()
    if status != 0:
        print(f'\n{bcolors.FAIL}Error occurred while setting up software')

    if interactive:
        posix_shell(jtag_console)
    elif leave_console_open:
        return jtag_console
    else:
        jtag_console.send('\x03')

    ssh_client.close()


def posix_shell(chan):
    oldtty = termios.tcgetattr(sys.stdin)
    try:
        tty.setraw(sys.stdin.fileno())
        tty.setcbreak(sys.stdin.fileno())
        chan.settimeout(0.0)

        chan.send('\n')

        while True:
            r, w, e = select.select([chan, sys.stdin], [], [])
            if chan in r:
                try:
                    data = chan.recv(512)
                    decoded_data = data.decode('utf-8')
                    if len(decoded_data) == 0:
                        break
                    sys.stdout.write(decoded_data)
                    sys.stdout.flush()
                except socket.timeout:
                    pass
            if sys.stdin in r:
                x = sys.stdin.read(1)
                if len(x) == 0:
                    break
                # make sure we read arrow keys
                if x == '\x1b':
                    x += sys.stdin.read(2)
                chan.send(x)

    finally:
        termios.tcsetattr(sys.stdin, termios.TCSADRAIN, oldtty)


def get_fpga_stats(console):
    console.send('get_top_stats\n')
    output = watch_command(console, keyboard_int=lambda: console.send('\x03'),
                           timeout=0.5)

    lines = output.split('\n')

    stats = {}
    for line in lines:
        if ':' in line:
            key, value = line.split(':')
            if key.startswith('\x1b[?1l\x1b>\x1b[?2004l'):
                key = key.split('\x1b[?1l\x1b>\x1b[?2004l')[1]
            stats[key] = int(value)

    return stats


class SwPktgen:
    def __init__(self, pktgen_server):
        self.pktgen_ssh_client = get_ssh_client(pktgen_server)
        self.pktgen = remote_command(self.pktgen_ssh_client, RUN_PKTGEN_CMD,
                                     pty=True)

    def wait_until_ready(self):
        watch_command(self.pktgen, keyboard_int=self.pktgen.close,
                      stop_pattern='## Done ##')

    def config(self, nb_src, nb_dest, nb_pkts, pkt_size, init_ip):
        max_src_ip = ipaddress.ip_address(init_ip) + nb_src - 1
        max_dst_ip = ipaddress.ip_address(init_ip) + nb_dest - 1

        commands = [
            f'set 0 count {nb_pkts}',
            f'range 0 dst port start {PORT}',
            f'range 0 src ip max {max_src_ip}',
            f'range 0 dst ip max {max_dst_ip}',
            f'range 0 size start {pkt_size}',
            f'range 0 size min {pkt_size}',
            f'range 0 size max {pkt_size}',
        ]

        run_console_commands(self.pktgen, commands, timeout=0.5,
                             console_pattern='\r\nPktgen:/> ')

    def start(self, rate):
        commands = [
            f'set 0 rate {rate}',
            'start 0',
        ]
        run_console_commands(self.pktgen, commands, timeout=0.5,
                             console_pattern='\r\nPktgen:/> ')

    def clear(self):
        run_console_commands(self.pktgen, 'clr', timeout=0.5,
                             console_pattern='\r\nPktgen:/> ')

    def close(self):
        self.pktgen.send('quit\n')
        time.sleep(0.1)
        self.pktgen_ssh_client.close()

    def get_nb_sent_pkts(self):
        self.pktgen.get_nb_sent_pkts()
        self.pktgen.send(
            'lua \'print(pktgen.portStats("all", "port")[0].opackets)\'\n')
        output = watch_command(
            self.pktgen, keyboard_int=lambda: self.pktgen.send('\x03'),
            stop_pattern='\r\n\\d+\r\n'
        )
        lines = output.split('\r\n')
        lines = [ln for ln in lines if ln.isdigit()]
        return int(lines[-1])

    def get_tx_rate(self):
        # TODO(sadok) Not sure if there is a way to check the TX rate here
        return 0


class HwPktgen:
    def __init__(self, pktgen_server, fpga_id, remote_dir, load_bitstream):
        self.pktgen = FpgaPktgen(pktgen_server, fpga_id, remote_dir,
                                 load_bitstream=load_bitstream)
        self.last_loaded_pcap = None
        self.nb_pcap_iters = 0

    def wait_until_ready(self):
        pass

    def config(self, nb_src, nb_dest, nb_pkts, pkt_size, init_ip):
        if nb_pkts % nb_dest != 0:
            sys.stderr.write('Number of packets it not a multiple of number of'
                             ' destinations')
            sys.exit(1)

        # note that we will generate a pcap with only nb_dest packets, this is
        # the minimum that we need
        nb_pcap_pkts = nb_dest

        pkt_size_in_flits = int(math.ceil(pkt_size / 64))
        total_nb_flits = nb_pcap_pkts * pkt_size_in_flits

        if total_nb_flits > MAX_NB_PCAP_FLITS:
            sys.stderr.write('pcap size exceeds maximum number of flits')
            sys.exit(1)

        script_path = os.path.dirname(os.path.abspath(__file__))

        pcap_path = (
            f'{script_path}/pcaps/'
            f'{nb_pcap_pkts}_{pkt_size}_{nb_src}_{nb_dest}.pcap'
        )

        # check if needed pcap already exists, otherwise create it
        if not os.path.exists(pcap_path):
            generate_pcap(nb_pcap_pkts, pcap_path, pkt_size, nb_src, nb_dest)

        # avoid loading same pcap
        # if self.last_loaded_pcap != pcap_path:
        self.last_loaded_pcap = pcap_path
        self.pktgen.load_pcap(pcap_path)

        self.nb_pcap_iters = int(nb_pkts/nb_pcap_pkts)
        self.pktgen.nb_pcap_iters = self.nb_pcap_iters

        self.pktgen.tx_window = int(nb_pkts/2)

    def start(self, rate):
        self.pktgen.nb_pcap_iters = self.nb_pcap_iters
        self.pktgen.rate = rate
        self.pktgen.start()

    def clear(self):
        self.pktgen.clear()

    def close(self):
        self.pktgen.stop()

    def get_nb_sent_pkts(self):
        stats = self.pktgen.get_top_stats()
        return stats['REG_GEN_PKT']

    def get_tx_rate(self):
        return self.pktgen.get_tx_xput()


def run_experiment(app_server, pktgen, pkt_size, nb_pkts, nb_cores, nb_cycles,
                   queues_per_core, fpga=None, console=None, dispatch=False,
                   start_hint=1, packet_gen_max=None, init_ip='192.168.0.0'):
    """Runs an experiment using a packet generator and an application."""

    signal.signal(signal.SIGINT, signal.default_int_handler)

    start_hint = max(1, start_hint)

    sw_instances = []
    sw_ssh_clients = []

    if console is None:
        app_ssh_client = get_ssh_client(app_server)
        console = launch_console(app_ssh_client, fpga=fpga)

    nb_dest = queues_per_core * nb_cores
    nb_src = nb_cores  # defines number of descriptor queues

    if dispatch:
        sw_ssh = get_ssh_client(app_server)
        sw = remote_command(
            sw_ssh,
            f'{RUN_DISPATCHER_CMD} {nb_cores} {PORT} {nb_cycles}',
            pty=True
        )
        sw_instances.append(sw)
        sw_ssh_clients.append(sw_ssh)
    else:
        for i in range(nb_cores):
            sw_ssh = get_ssh_client(app_server)
            sw = remote_command(
                sw_ssh,
                f'{RUN_APP_CMD} {i} {PORT} {queues_per_core} '
                f'{nb_cycles}',
                pty=True,
                print_command=True
            )
            sw_instances.append(sw)
            sw_ssh_clients.append(sw_ssh)

    def interrupt_all_sw():
        for sw in sw_instances:
            sw.send('\x03')

    # wait for software to start
    watch_command(sw_instances[-1], keyboard_int=interrupt_all_sw,
                  stop_pattern='Goodput: 0 Mbps  #bytes:.*')

    # if a sw instance has finished, something wrong happened. We try rebooting
    if sw_instances[0].exit_status_ready():
        watch_command(sw_instances[0], timeout=1)
        console.send('\x03')
        return None, None

    pktgen.config(nb_src, nb_dest, nb_pkts, pkt_size, init_ip)

    total_bytes = 0
    expected_bytes = 0
    zero_loss_rate = 0

    for rate in range(start_hint, 101):
        pktgen.start(rate)

        opackets = 0
        # make sure all packets have been sent
        while opackets < nb_pkts:
            opackets = pktgen.get_nb_sent_pkts()
            time.sleep(0.5)

        pktgen.clear()

        expected_bytes += nb_pkts * pkt_size

        # check number of received packets on software
        total_bytes = 0
        for sw in sw_instances:
            # make sure it is done receiving packets
            output = watch_command(
                sw, keyboard_int=lambda: sw.send('\x03'),
                stop_pattern='Goodput: [^0].* Mbps  #bytes:.*\r\n', timeout=20,
                max_match_length=8192
            )
            output = watch_command(
                sw, keyboard_int=lambda: sw.send('\x03'),
                stop_pattern='Goodput: 0 Mbps  #bytes:.*\r\n'
            )
            lines = output.split('\n')
            if len(lines) >= 2:
                line = lines[-2]
            else:
                line = lines[-1]

            nb_bytes = re.search(r'#bytes: (\d+)', line).group(1)

            if nb_bytes == 0:
                console.send('\x03')  # Exit console

                # exit sw instances
                print('exiting sw')
                for sw in sw_instances:
                    sw.send('\x03')

                time.sleep(0.1)

                for sw_ssh in sw_ssh_clients:
                    sw_ssh.close()
                return None, None

            total_bytes += int(nb_bytes)

        if total_bytes != expected_bytes:
            print(f'Received {total_bytes}/{expected_bytes} bytes.')
            break

        zero_loss_rate = rate

    console.send('\x03')  # Exit console

    # exit sw instances
    print('exiting sw')
    for sw in sw_instances:
        sw.send('\x03')

    time.sleep(0.1)

    for sw_ssh in sw_ssh_clients:
        sw_ssh.close()

    # pktgen_tx = pktgen.get_tx_rate()

    return zero_loss_rate, 0 # pktgen_tx


@click.command()
@click.argument('server')
@click.option('--pktgen', default=None,
              help='Specify pktgen server. Otherwise use interactive mode.')
@click.option('--power-cycle/--no-power-cycle', default=False,
              help='Enable power cycling in case of synchronization fail.')
@click.option('--reboot/--no-reboot', default=False,
              help='Always reboot after loading bitstream.')
@click.option('--fpga', default=DEFAULT_FPGA, show_default=True,
              help='Choose the FPGA.')
@click.option('--outlet', default=DEFAULT_OUTLET, show_default=True,
              help='Specify outlet IP.')
@click.option('--aux-server', default=None, show_default=True,
              help='Specify aux server. By default it is the same as pktgen.')
@click.option('--dsc-buf-size', default=[DEFAULT_DSC_BUF_SIZE],
              show_default=True, type=int, multiple=True,
              help='Buffer size used by each software queue.')
@click.option('--pkt-buf-size', default=[DEFAULT_PKT_BUF_SIZE],
              show_default=True, type=int, multiple=True,
              help='Buffer size used by each software queue.')
@click.option('--tx-credits', default=[DEFAULT_NB_TX_CREDITS],
              show_default=True, type=click.IntRange(256, 1000), multiple=True,
              help='Set number of in-flight descriptors allowed (credits).')
@click.option('--eth-port', default=[DEFAULT_ETH_PORT],
              show_default=True, type=click.IntRange(0, 1), multiple=True,
              help='Set Ethernet port to use.')
@click.option('--fallback-queues', default=[DEFAULT_NB_FALLBACK_QUEUES],
              show_default=True, multiple=True,
              help='Set number of in-flight descriptors allowed (credits).')
@click.option('--desc-per-pkt/--reactive-desc', default=False,
              show_default=True, help='Use a descriptor per packet or reactive'
              ' descriptors (default).')
@click.option('--enable-rr/--disable-rr', default=False, show_default=True,
              help='Enable/Disable packet round robin to fallback queues.')
@click.option('--batch-size', default=[DEFAULT_BATCH_SIZE], show_default=True,
              type=int, multiple=True, help='Number of packets in a batch.')
@click.option('--pkt-size', default=[DEFAULT_PKT_SIZE], show_default=True,
              type=int, multiple=True, help='Specify the packet size.')
@click.option('--nb-pkts', default=DEFAULT_NB_PKTS, show_default=True,
              help='Specify the number of packets used in each experiment.')
@click.option('--nb-cores', default=[1], show_default=True, multiple=True,
              type=int, help='Specify the number of cores.')
@click.option('--nb-cycles', default=[0], show_default=True, multiple=True,
              type=int, help='Specify the number of cycles to spin for every '
              'batch.')
@click.option('--queues-per-core', default=[1], show_default=True, type=int,
              multiple=True, help='Specify the number of queues in each core.')
@click.option('--results-file', default='results.csv', show_default=True,
              help='Specify file to save results.')
@click.option('--runs', default=1, help='Number of runs for each experiment.')
@click.option('--dispatch/--no-dispatch', default=False,
              help='Use single queue and a dispatch core. This ignores '
              '--queues-per-core and uses an extra core for the dispacther.')
@click.option('--fpga-pktgen/--sw-pktgen', default=False,
              help='Use FPGA packet generator.')
def main(server, pktgen, power_cycle, reboot, fpga, outlet, aux_server,
         dsc_buf_size, pkt_buf_size, tx_credits, eth_port, fallback_queues,
         desc_per_pkt, enable_rr, batch_size, pkt_size, nb_pkts, nb_cores,
         nb_cycles, queues_per_core, results_file, runs, dispatch, fpga_pktgen):
    """Run frontdoor experiment.

    SERVER is the server that has the FPGA.
    """

    if aux_server is None:
        aux_server = pktgen

    # if pktgen is not specified we only run the setup in interactive mode
    if pktgen is None:
        print('Running in interactive mode')
        setup(
            server, outlet, dsc_buf_size[0], pkt_buf_size[0], tx_credits[0],
            eth_port[0], fallback_queues[0], desc_per_pkt, enable_rr,
            batch_size[0], aux_server, power_cycle=power_cycle, reboot=reboot,
            fpga=fpga, interactive=True
        )
        sys.exit(0)

    def get_pktgen_obj():
        if fpga_pktgen:
            return HwPktgen(pktgen, DEFAULT_PKTGEN_FPGA, FPGA_PKTGEN_PATH, True)
        return SwPktgen(pktgen)

    pktgen_obj = get_pktgen_obj()

    if results_file.endswith('.csv'):
        results_file = results_file[:-4]

    if dispatch:
        results_file += '-dispatch'

    results_file += '.csv'

    hints = defaultdict(lambda: 1)
    results_tracker = defaultdict(int)

    # if the results file exists, we continue from where we stopped
    try:
        with open(results_file, 'r') as f:
            next(f)  # make sure we skip the header
            for ln in f:
                values = ln.split(',')
                exp_string = ','.join(values[:-2])
                results_tracker[exp_string] += 1
                rate = int(values[-2])
                rate = max(rate-2, 1)
                hints[exp_string] = rate
                print(f'hint  {exp_string}: {rate}')
    except FileNotFoundError:
        with open(results_file, 'w') as f:
            f.write('dsc_buf_s,pkt_buf_s,batch_s,pkt_s,cores,cycles,queues,'
                    'rate,pktgen_tx\n')

    total_duration = 0
    nb_runs = 0

    pktgen_obj.wait_until_ready()

    for _ in range(runs):
        experiments = itertools.product(
            dsc_buf_size, pkt_buf_size, tx_credits, eth_port, fallback_queues,
            desc_per_pkt, enable_rr, batch_size, pkt_size, nb_cores, nb_cycles,
            queues_per_core
        )
        for exp in experiments:
            (dsc_buf_s, pkt_buf_s, tx_cred, eth_p, fb_q, dpp, en_rr, batch_s,
             pkt_s, cores, cycles, queues) = exp
            exp_string = ','.join(str(i) for i in exp)

            if results_tracker[exp_string] >= runs:
                print(f'Skipping "{exp_string}"')
                continue

            nb_trials = 10
            for trial in range(nb_trials):
                start_hint = hints[exp_string]
                start_time = time.time()
                print('Running with:')

                def print_current_experiment():
                    print('  dsc buffer size:', dsc_buf_s)
                    print('  pkt buffer size:', pkt_buf_s)
                    print('  tx credits:', tx_cred)
                    print('  ethernet port:', eth_p)
                    print('  fallback queues:', fb_q)
                    print('  descriptor per packet:', dpp)
                    print('  enable round robin:', en_rr)
                    print('  batch size:', batch_s)
                    print('  pkt size:', pkt_s)
                    print('  cores:', cores)
                    print('  cycles:', cycles)
                    print('  queues:', queues)

                print_current_experiment()

                # should_reboot = reboot or (trial > 0)
                should_reboot = reboot

                jtag_console = setup(
                    server, outlet, dsc_buf_s, pkt_buf_s, tx_cred, eth_p, fb_q,
                    dpp, en_rr, batch_s, aux_server, power_cycle=power_cycle,
                    reboot=should_reboot, fpga=fpga, leave_console_open=True
                )

                if should_reboot:
                    pktgen_obj = get_pktgen_obj()

                rate, pktgen_tx = run_experiment(
                    server, pktgen_obj, pkt_s, nb_pkts, cores, cycles, queues,
                    fpga=fpga, console=jtag_console, dispatch=dispatch,
                    start_hint=start_hint
                )

                if rate == 0 and start_hint > 1:
                    # We were too generous in our start hint, we repeat the
                    # measurement with a more conservative value
                    hints[exp_string] = int(start_hint/2)
                    continue

                if rate is None:
                    print('Error, will try rebooting')
                    continue

                hints[exp_string] = max(rate-2, 1)

                print('Result with:')
                print_current_experiment()
                print('-------------------')
                print('rate:', rate)
                print('pktgen tx:', pktgen_tx)
                print('-------------------')

                with open(results_file, 'a') as f:
                    f.write(f'{exp_string},{rate},{pktgen_tx}\n')

                results_tracker[exp_string] += 1

                finish_time = time.time()
                run_duration = finish_time - start_time
                total_duration += run_duration
                nb_runs += 1
                avg_duration = total_duration / nb_runs
                print(f'Run took {run_duration}s  average: {avg_duration}s')
                break

            if trial == nb_trials:
                print(f'Failed to run same experiment {trial} times.')
                sys.exit(4)

    pktgen_obj.close()


if __name__ == "__main__":
    main()
