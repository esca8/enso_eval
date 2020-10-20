#!/usr/bin/env python3

import os
import signal
import subprocess
import sys
import time
import select
import termios
import tty
import socket

import click
import paramiko

EVAL_PATH = '/home/sadok/frontdoor/frontdoor_eval'
PKTGEN_PATH = '/home/zzhao1/dpdk/pktgen-dpdk-pktgen-3.4.9-bak'
RESULTS_PATH = '.'
DEFAULT_FPGA = '1-12'
DEFAULT_BUF_SIZE = 8191
DEFAULT_OUTLET = '192.168.1.5'
DEFAULT_PKT_SIZE = 64

LOAD_BITSTREAM_CMD = f'{EVAL_PATH}/helper_scripts/load_bitstream.sh'
RUN_CONSOLE_CMD = f'{EVAL_PATH}/helper_scripts/run_console.sh'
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


def remote_command(client, command, pty=False):
    transport = client.get_transport()
    session = transport.open_session()

    if pty:
        session.setblocking(0)
        session.get_pty()

    session.exec_command(command)

    return session


def download_file(host, remote_path, local_path):
    subprocess.run(['scp', '-r', f'{host}:{remote_path}', local_path])


def remove_remote_file(host, remote_path):
    subprocess.run(['ssh', host, 'rm', remote_path])


def watch_command(command, stop_condition=None, keyboard_int=None,
                  timeout=None):
    if stop_condition is None:
        stop_condition = command.exit_status_ready

    if timeout is not None:
        deadline = time.time() + timeout

    output = ''

    try:
        while not stop_condition():
            time.sleep(0.01)

            if command.recv_ready():
                data = command.recv(512)
                decoded_data = data.decode('utf-8')
                output += decoded_data
                sys.stdout.write(decoded_data)
                sys.stdout.flush()

            if command.recv_stderr_ready():
                data = command.recv_stderr(512)
                decoded_data = data.decode('utf-8')
                output += decoded_data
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

    app.send(f'set_jtag {device}\n')
    watch_command(app, keyboard_int=lambda: app.send('\x03'), timeout=1)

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


def setup_fpga(server, server_outlet_ip, buf_size, aux_machine,
               power_cycle=False, reboot=False, fpga=None, interactive=False):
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

        app = launch_console(ssh_client, ensure_clean=True, fpga=fpga)
        if app is not None:
            break

        print('Registers are not zeroed, reloading bitstream')

    commands = [
        'get_top_stats',
        f'set_buf_size {buf_size}',
        'read_pcie',
    ]

    for cmd in commands:
        app.send(cmd + '\r\n')
        watch_command(app, keyboard_int=lambda: app.send('\x03'), timeout=1)

    sw_setup = remote_command(ssh_client, f'{SETUP_SW_CMD} {buf_size}',
                              pty=True)
    watch_command(sw_setup, keyboard_int=lambda: sw_setup.send('\x03'))
    status = sw_setup.recv_exit_status()
    if status != 0:
        print(f'\n{bcolors.FAIL}Error occurred while setting up software')

    if interactive:
        posix_shell(app)
    else:
        app.send('\x03')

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


def get_pktgen_command(rate, pkt_size, duration):
    return f'{RUN_PKTGEN_CMD} {PKTGEN_PATH} {rate} {pkt_size} {duration}'


def run_experiment(app_server, pktgen_server, pkt_size, duration=2000,
                   fpga=None):
    """Runs an experiment using a packet generator and an application.

    duration: duration that pktgen will send packets (in ms)
    Return: rate from 0 to 100 of zero loss throughput.
    The experiment ends when the packet generator process exits. Therefore the
    packet generator should be programmed to exit at some point, otherwise the
    experiment will never finish.
    """

    app_command = '/home/sadok/app.sh'

    signal.signal(signal.SIGINT, signal.default_int_handler)

    pktgen_ssh_client = get_ssh_client(pktgen_server)
    app_ssh_client = get_ssh_client(app_server)

    console = launch_console(app_ssh_client, fpga=fpga)

    app = remote_command(app_ssh_client, app_command, pty=True)

    # TODO(sadok) may try multiple times to get more data points

    # determine zero loss throughput
    rate = 1
    pps = 0
    bps = 0
    while rate <= 100:
        print('Trying rate:', rate)

        time.sleep(5)  # ensure that app has started

        pktgen_command = get_pktgen_command(rate, pkt_size, duration)
        pktgen = remote_command(pktgen_ssh_client, pktgen_command, pty=True)

        # output_process = pktgen
        output_process = app

        watch_command(output_process, stop_condition=pktgen.exit_status_ready,
                      keyboard_int=pktgen.close)

        time.sleep(1)

        stats = get_fpga_stats(console)
        if stats['IN_PKT'] != stats['DMA_PKT']:
            # packets were dropped by the FPGA
            break

        download_file(pktgen_server, f'{PKTGEN_PATH}/pps{pkt_size}.txt',
                      RESULTS_PATH)
        download_file(pktgen_server, f'{PKTGEN_PATH}/bps{pkt_size}.txt',
                      RESULTS_PATH)

        with open(f'pps{pkt_size}.txt') as f:
            pps = float(f.read())

        with open(f'bps{pkt_size}.txt') as f:
            bps = float(f.read())

        rate += 1

    rate -= 1

    app.send('\x03')  # Exit app
    console.send('\x03')  # Exit console

    app_ssh_client.close()
    pktgen_ssh_client.close()

    return rate, pps, bps


@click.command()
@click.argument('server')
@click.option('--pktgen', default=None,
              help='Specify pktgen server. Otherwise use interactive mode.')
@click.option('--power-cycle/--no-power-cycle', default=False,
              help='Enable power cycling in case of synchronization fail.')
@click.option('--reboot/--no-reboot', default=False,
              help='Always reboots after loading bitstream.')
@click.option('--fpga', default=DEFAULT_FPGA, show_default=True,
              help='Choose the FPGA.')
@click.option('--outlet', default=DEFAULT_OUTLET, show_default=True,
              help='Specify outlet IP.')
@click.option('--aux-server', default=None, show_default=True,
              help='Specify aux server. By default it is the same as pktgen.')
@click.option('--buf-size', default=[DEFAULT_BUF_SIZE], show_default=True,
              multiple=True, help='Buffer size used by each software queue.')
@click.option('--pkt-size', default=[DEFAULT_PKT_SIZE], show_default=True,
              multiple=True, help='Specify the packet size.')
def main(server, pktgen, power_cycle, reboot, fpga, outlet, aux_server,
         buf_size, pkt_size):
    """Run frontdoor experiment.

    SERVER is the server that has the FPGA.
    """

    if aux_server is None:
        aux_server = pktgen

    # TODO(sadok) iterate over vector product of pkt sizes and buf sizes

    # if pktgen is not specified we only run the setup in interactive mode
    if pktgen is None:
        print('Running in interactive mode')
        setup_fpga(server, outlet, buf_size[0], aux_server,
                   power_cycle=power_cycle, reboot=reboot, fpga=fpga,
                   interactive=True)
    else:
        setup_fpga(server, outlet, buf_size[0], aux_server,
                   power_cycle=power_cycle, reboot=reboot, fpga=fpga)

        rate, pps, bps = run_experiment(server, pktgen, 1518, fpga=fpga)
        print('rate:', rate, pps, bps)


if __name__ == "__main__":
    main()
