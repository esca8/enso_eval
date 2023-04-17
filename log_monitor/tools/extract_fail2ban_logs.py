#!/usr/bin/env python3

from pathlib import Path

import click


def extract_fail2ban_logs_from_file(config_file: Path) -> list[str]:
    assert not config_file.is_dir()

    with open(config_file, "r") as f:
        lines = f.readlines()

    log_lines = []
    for line in lines:
        if line.startswith("#"):
            continue
        if line.strip() == "":
            continue

        log_lines.append(line)

    return log_lines


def extract_fail2ban_logs_from_dir(config_dir: Path) -> list[str]:
    if config_dir.is_dir():
        files = config_dir.glob("apache*")
    else:
        files = [config_dir]

    log_lines = []
    for f in files:
        # Make sure we do not include directories.
        if f.is_dir():
            continue
        print(f"processing {f}")
        log_lines.extend(extract_fail2ban_logs_from_file(f))
    return log_lines


@click.command()
@click.argument(
    "config_dir",
    type=click.Path(
        exists=True, file_okay=True, dir_okay=True, path_type=Path
    ),
)
@click.argument("save_file", type=click.Path(path_type=Path))
def main(config_dir: Path, save_file: Path) -> None:
    logs = extract_fail2ban_logs_from_dir(config_dir)
    with open(save_file, "w") as f:
        for log_line in logs:
            f.write(f"{log_line}")


if __name__ == "__main__":
    main()
