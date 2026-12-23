#!/usr/bin/python3
import json, os, sys
pid = os.fork()
if pid == 0:
    os.execv('/opt/verus/z3', ['z3', *sys.argv[1:]])
waited, status, usage = os.wait4(pid, 0)
record = {'pid': waited, 'argv': sys.argv[1:], 'user_us': int(usage.ru_utime * 1000000), 'system_us': int(usage.ru_stime * 1000000)}
line = (json.dumps(record, sort_keys=True, separators=(',', ':')) + '\n').encode()
fd = os.open(os.environ['VERUS_Z3_ACCOUNTING'], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
os.write(fd, line)
os.close(fd)
raise SystemExit(os.waitstatus_to_exitcode(status))
