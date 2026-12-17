#!/usr/bin/env bash
# A fake journalctl for the install tests (the test containers have no systemd journal).
# It prints /var/log/fake-journal.log, the lines a test wrote there as the agent's log, and
# ignores its options. Without that file it prints nothing, like an empty journal.
cat /var/log/fake-journal.log 2>/dev/null
exit 0
