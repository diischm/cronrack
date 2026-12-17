"""Run a command on a fake terminal and type a secret once its prompt has turned echo off.

    python3 pty_type.py SECRET_FILE PROMPT COMMAND...

Waits (up to 30 s) until PROMPT appears in the output AND the terminal's ECHO flag is off,
then types the contents of SECRET_FILE. Typing earlier would let the terminal itself echo
the secret, which says nothing about the command. Prints everything the command printed
and exits with its exit code. Runs inside the throwaway install-test container.
"""

import os
import pty
import select
import sys
import termios
import time


def main() -> int:
    secret_file, prompt, command = sys.argv[1], sys.argv[2].encode(), sys.argv[3:]
    with open(secret_file, "rb") as handle:
        secret = handle.read()
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp(command[0], command)
    output = b""
    typed = False
    deadline = time.monotonic() + 30
    while True:
        if not typed and prompt in output and not termios.tcgetattr(fd)[3] & termios.ECHO:
            os.write(fd, secret)
            typed = True
        if time.monotonic() > deadline:
            os.kill(pid, 9)
            break
        ready, _, _ = select.select([fd], [], [], 0.05)
        if ready:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            output += chunk
    _, status = os.waitpid(pid, 0)
    sys.stdout.write(output.decode(errors="replace"))
    return os.waitstatus_to_exitcode(status)


if __name__ == "__main__":
    sys.exit(main())
