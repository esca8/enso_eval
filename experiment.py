#!/usr/bin/env python3

import itertools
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

import click
import paramiko

EVAL_PATH = '/home/sadok/frontdoor/frontdoor_eval'
RESULTS_PATH = '.'
DEFAULT_FPGA = '1-13'
DEFAULT_BUF_SIZE = 8191
DEFAULT_HEAD_UPDATE_PERIOD = 64
DEFAULT_BATCH_SIZE = 64
DEFAULT_OUTLET = '192.168.1.5'
DEFAULT_PKT_SIZE = 64
DEFAULT_NB_PKTS = 10000000
PORT = 80
SW_STARTUP_DELAY = 5  # amount of time (in sec.) we wait for software to start

LOAD_BITSTREAM_CMD = f'{EVAL_PATH}/helper_scripts/load_bitstream.sh'
RUN_CONSOLE_CMD = f'{EVAL_PATH}/helper_scripts/run_console.sh'
RUN_APP_CMD = f'{EVAL_PATH}/helper_scripts/run_app.sh'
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
                  timeout=None, stdout=True, stderr=True, stop_pattern=None,
                  max_match_length=128):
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

    run_console_commands(app, f'set_jtag {device}\n')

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


def setup(server, server_outlet_ip, buf_size, head_update, batch_size,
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
        f'set_buf_size {buf_size}',
    ]

    run_console_commands(jtag_console, commands)

    sw_setup = remote_command(
        ssh_client, f'{SETUP_SW_CMD} {buf_size} {head_update} {batch_size}',
        pty=True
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


def run_experiment(app_server, pktgen_server, pkt_size, nb_pkts, nb_cores,
                   queues_per_core, fpga=None, console=None):
    """Runs an experiment using a packet generator and an application."""

    signal.signal(signal.SIGINT, signal.default_int_handler)

    pktgen_ssh_client = get_ssh_client(pktgen_server)

    sw_instances = []
    sw_ssh_clients = []

    if console is None:
        app_ssh_client = get_ssh_client(app_server)
        console = launch_console(app_ssh_client, fpga=fpga)

    nb_rules = queues_per_core * nb_cores

    pktgen = remote_command(pktgen_ssh_client, RUN_PKTGEN_CMD, pty=True)

    for i in range(nb_cores):
        sw_ssh = get_ssh_client(app_server)
        sw = remote_command(
            sw_ssh, f'{RUN_APP_CMD} {i} {PORT} {nb_rules} {queues_per_core}',
            pty=True
        )
        sw_instances.append(sw)
        sw_ssh_clients.append(sw_ssh)

    def interrupt_all_sw():
        for sw in sw_instances:
            sw.send('\x03')

    # wait for software to start
    watch_command(sw_instances[-1], keyboard_int=lambda: interrupt_all_sw(),
                  stop_pattern='Goodput: 0 Mbps  #pkts:.*')
    watch_command(pktgen, keyboard_int=pktgen.close, stop_pattern='## Done ##')

    # if a sw instance has finished, something wrong happened. We try rebooting
    if sw_instances[0].exit_status_ready():
        watch_command(sw_instances[0], timeout=1)
        pktgen.send('quit\n')
        time.sleep(0.1)
        pktgen_ssh_client.close()
        console.send('\x03')
        return None

    commands = [
        f'set 0 count {nb_pkts}',
        f'range 0 dst port start {PORT}',
        f'range 0 src ip max 192.168.0.{nb_rules - 1}',
        f'range 0 size start {pkt_size}',
        f'range 0 size min {pkt_size}',
        f'range 0 size max {pkt_size}',
    ]

    run_console_commands(pktgen, commands, timeout=0.5)

    rx_pkts = 0
    expected_rx_pkts = 0
    zero_loss_rate = 0

    for rate in range(1, 101):
        commands = [
            f'set 0 rate {rate}',
            'start 0',
        ]
        run_console_commands(pktgen, commands, timeout=0.5)

        opackets = 0
        # make sure all packets have been sent
        while opackets < nb_pkts:
            pktgen.send(
                'lua \'print(pktgen.portStats("all", "port")[0].opackets)\'\n')
            output = watch_command(
                pktgen, keyboard_int=lambda: pktgen.send('\x03'),
                stop_pattern='\r\n\\d+\r\n'
            )
            lines = output.split('\r\n')
            lines = [ln for ln in lines if ln.isdigit()]
            opackets = int(lines[-1])

        expected_rx_pkts += nb_pkts

        # check number of received packets on software
        rx_pkts = 0
        for sw in sw_instances:
            # make sure it is done receiving packets
            output = watch_command(sw, keyboard_int=lambda: sw.send('\x03'),
                                   stop_pattern='Goodput: 0 Mbps  #pkts:.*\r\n')
            lines = output.split('\n')
            line = lines[-2]
            pkts = re.search(r'#pkts: (.*)', line).group(1)

            rx_pkts += int(pkts)

        if rx_pkts != expected_rx_pkts:
            # stats = get_fpga_stats(console)
            print('rx_pkts:', rx_pkts, 'expected_rx_pkts:', expected_rx_pkts)
            # if stats['PKT_DROP'] != 0:
            #     print('Some packets were dropped by rules, jtag console:')
            #     posix_shell(console)
            break

        zero_loss_rate = rate

    pktgen.send('quit\n')
    time.sleep(0.1)
    pktgen_ssh_client.close()

    console.send('\x03')  # Exit console

    # exit sw instances
    print('exiting sw')
    for sw in sw_instances:
        sw.send('\x03')

    time.sleep(0.1)

    for sw_ssh in sw_ssh_clients:
        sw_ssh.close()

    return zero_loss_rate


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
@click.option('--buf-size', default=[DEFAULT_BUF_SIZE], show_default=True,
              type=int, multiple=True,
              help='Buffer size used by each software queue.')
@click.option('--head-update', default=[DEFAULT_HEAD_UPDATE_PERIOD],
              show_default=True, type=int, multiple=True,
              help='Number of packets between FPGA header pointer updates.')
@click.option('--batch_size', default=[DEFAULT_BATCH_SIZE], show_default=True,
              type=int, multiple=True, help='Number of packets in a batch.')
@click.option('--pkt-size', default=[DEFAULT_PKT_SIZE], show_default=True,
              type=int, multiple=True, help='Specify the packet size.')
@click.option('--nb-pkts', default=DEFAULT_NB_PKTS, show_default=True,
              help='Specify the number of packets used in each experiment.')
@click.option('--nb-cores', default=[1], show_default=True, multiple=True,
              type=int, help='Specify the number of cores.')
@click.option('--queues-per-core', default=[1], show_default=True, type=int,
              multiple=True, help='Specify the number of queues in each core.')
@click.option('--results-file', default='results.csv', show_default=True,
              help='Specify file to save results.')
@click.option('--runs', default=1, help='Number of runs for each experiment.')
def main(server, pktgen, power_cycle, reboot, fpga, outlet, aux_server,
         buf_size, head_update, batch_size, pkt_size, nb_pkts, nb_cores,
         queues_per_core, results_file, runs):
    """Run frontdoor experiment.

    SERVER is the server that has the FPGA.
    """

    if aux_server is None:
        aux_server = pktgen

    # if pktgen is not specified we only run the setup in interactive mode
    if pktgen is None:
        print('Running in interactive mode')
        setup(
            server, outlet, buf_size[0], head_update[0], batch_size[0],
            aux_server, power_cycle=power_cycle, reboot=reboot, fpga=fpga,
            interactive=True
        )
        sys.exit(0)

    if not results_file.endswith('.csv'):
        results_file += '.csv'

    with open(results_file, 'w') as f:
        f.write('buf_s,h_upd,batch_s,pkt_s,cores,queues,rate\n')

    experiments = itertools.product(
        buf_size, head_update, batch_size, pkt_size, nb_cores, queues_per_core
    )

    for buf_s, h_upd, batch_s, pkt_s, cores, queues in experiments:
        for _ in range(runs):
            for trial in range(3):
                print('Running with:')
                print('  buffer size:', buf_s)
                print('  header pointer update:', h_upd)
                print('  batch size:', batch_s)
                print('  pkt size:', pkt_s)
                print('  cores:', cores)
                print('  queues:', queues)

                should_reboot = reboot or (trial > 0)
                jtag_console = setup(
                    server, outlet, buf_s, h_upd, batch_s, aux_server,
                    power_cycle=power_cycle, reboot=should_reboot, fpga=fpga,
                    leave_console_open=True
                )
                rate = run_experiment(
                    server, pktgen, pkt_s, nb_pkts, cores, queues, fpga=fpga,
                    console=jtag_console
                )

                if rate is None:
                    print('Error, will try rebooting')
                    continue

                print('Result with:')
                print('  buffer size:', buf_s)
                print('  header pointer update:', h_upd)
                print('  batch size:', batch_s)
                print('  pkt size:', pkt_s)
                print('  cores:', cores)
                print('  queues:', queues)
                print('-------------------')
                print('rate:', rate)
                print('-------------------')

                with open(results_file, 'a') as f:
                    f.write(f'{buf_s},{h_upd},{pkt_s},{cores},{queues},{rate}'
                            '\n')
                break


if __name__ == "__main__":
    main()
