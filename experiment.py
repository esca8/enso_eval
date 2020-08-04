#!/usr/bin/env python3

import os
import signal
import subprocess
import sys
import time

import paramiko

EVAL_PATH = '/home/sadok/frontdoor/frontdoor_eval'

LOAD_BITSTREAM_CMD = f'{EVAL_PATH}/helper_scripts/load_bitstream.sh'
RUN_CONSOLE_CMD = f'{EVAL_PATH}/helper_scripts/run_console.sh'
SETUP_SW_CMD = f'{EVAL_PATH}/helper_scripts/setup_sw.sh'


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


def watch_command(command, stop_condition=None, keyboard_interrupt=None,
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
        if keyboard_interrupt is None:
            raise
        keyboard_interrupt()
        raise

    return output


def setup_fpga(server, nb_cores, buf_size):
    signal.signal(signal.SIGINT, signal.default_int_handler)

    ssh_client = get_ssh_client(server)

    retries = 0
    while True:
        app = remote_command(ssh_client, LOAD_BITSTREAM_CMD, pty=True)
        watch_command(app, keyboard_interrupt=lambda: app.send('\x03'))
        status = app.recv_exit_status()
        if status == 0:
            break

        retries += 1
        if retries >= 5:
            print(f'Failed to load bitstream {retries} times')
            sys.exit(2)

        print('failed to load bitstream, retrying')

    app = remote_command(ssh_client, 'sudo reboot')
    watch_command(app, keyboard_interrupt=lambda: app.send('\x03'))
    ssh_client.close()

    time.sleep(2)

    ssh_client = get_ssh_client(server, nb_retries=100)

    # HACK the first time we run the console it fails, so we exit and run again
    app = remote_command(ssh_client, RUN_CONSOLE_CMD, pty=True)
    watch_command(app, keyboard_interrupt=lambda: app.send('\x03'), timeout=10)
    app.send('\x03')  # Exit console
    time.sleep(1)

    retries = 0
    while True:
        app = remote_command(ssh_client, RUN_CONSOLE_CMD, pty=True)
        watch_command(app, keyboard_interrupt=lambda: app.send('\x03'),
                      timeout=10)

        # TODO(sadok) check regs and stats to ensure they are clean

        app.send('source path.tcl\n')
        output = watch_command(app, keyboard_interrupt=lambda: app.send('\x03'),
                               timeout=2)
        lines = output.split('\n')
        lines = [ln for ln in lines if '@1#1-12#Intel ' in ln and ': ' in ln]

        if len(lines) == 1:
            break

        app.send('\x03')

        retries += 1
        if retries >= 5:
            print(f'Failed to determine device {retries} times')
            sys.exit(3)

        print('Can\'t determine device, retrying')
        time.sleep(1)

    device = lines[0].split(':')[0]

    commands = [
        f'set_jtag {device}',
        'get_top_stats',
        f'set_buf_size {buf_size}',
        f'set_core_num {nb_cores}',
        'read_pcie',
    ]

    for cmd in commands:
        app.send(cmd + '\n')
        watch_command(app, keyboard_interrupt=lambda: app.send('\x03'),
                      timeout=1)

    app.send('\x03')  # Exit console
    time.sleep(1)

    app = remote_command(ssh_client, SETUP_SW_CMD, pty=True)
    watch_command(app, keyboard_interrupt=lambda: app.send('\x03'))

    ssh_client.close()


def run_experiment(app_command, app_server, pktgen_command, pktgen_server):
    """Runs an experiment using a packet generator and an application.

    The experiment ends when the packet generator process exits. Therefore the
    packet generator should be programmed to exit at some point, otherwise the
    experiment will never finish.
    """

    signal.signal(signal.SIGINT, signal.default_int_handler)

    pktgen_ssh_client = get_ssh_client(pktgen_server)
    app_ssh_client = get_ssh_client(app_server)

    app = remote_command(app_ssh_client, app_command, pty=True)

    time.sleep(5)  # ensure that app has started

    pktgen = remote_command(pktgen_ssh_client, pktgen_command, pty=True)

    # output_process = pktgen
    output_process = app

    try:
        watch_command(output_process, stop_condition=pktgen.exit_status_ready,
                      keyboard_interrupt=pktgen.close)
    finally:
        app.send('\x03')  # Ctrl+C
        time.sleep(1)
        try:
            app.close()
        except paramiko.ssh_exception.ProxyCommandFailure:  # paramiko bug
            pass

        app_ssh_client.close()

        pktgen_ssh_client.close()


def main():
    if (len(sys.argv) != 4):
        sys.stderr.write(f'usage: {sys.argv[0]} <server> <nb cores> <buf size>'
                         '\n')
        sys.exit(1)

    server = sys.argv[1]
    nb_cores = int(sys.argv[2])
    buf_size = int(sys.argv[3])

    setup_fpga(server, nb_cores, buf_size)

    # TODO(sadok) write a pktgen script to measure zero-loss throughput to use
    # here
    # run_experiment()


if __name__ == "__main__":
    main()
